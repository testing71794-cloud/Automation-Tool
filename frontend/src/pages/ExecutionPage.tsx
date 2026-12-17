import { useEffect, useMemo, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { ClearModuleDataButton } from '@/components/ClearModuleDataButton'
import {
  ExecutionDownloadActions,
  MultiDeviceExecutionPanel,
} from '@/components/MultiDeviceExecutionPanel'
import {
  CheckCircle2,
  Cpu,
  Download,
  Play,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldCheck,
  Smartphone,
  Square,
  Terminal,
  Upload,
  Wifi,
  X,
  XCircle,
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
  ProgressBar,
  SectionCard,
} from '@/components/ui/card'
import { cn, statusBadge } from '@/lib/utils'
import { useProject } from '@/lib/project'
import {
  type ExecutionHandoffState,
  saveWorkflowContext,
} from '@/lib/workflowContext'

const ACTIVE_RUN_STATUSES = new Set(['queued', 'pending', 'running', 'cancelling'])
const DEFAULT_ANDROID_APPIUM_URL = 'http://127.0.0.1:4723'
/** Apple UDID pattern (8-16 hex with dash) — never treat as an Android serial. */
const IOS_UDID_RE = /^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}$/

function isActiveRunStatus(status?: string | null) {
  return ACTIVE_RUN_STATUSES.has(String(status || '').toLowerCase())
}

function looksLikeIosUdid(udid: string | null | undefined): boolean {
  return IOS_UDID_RE.test(String(udid || '').trim())
}

function deviceMatchesPlatform(device: { udid?: string; platform?: string } | null | undefined, plat: 'android' | 'ios') {
  if (!device?.udid) return false
  const declared = String(device.platform || '').toLowerCase()
  if (declared === 'android' || declared === 'ios') return declared === plat
  // Fall back to UDID shape when inventory omitted platform.
  return plat === 'ios' ? looksLikeIosUdid(device.udid) : !looksLikeIosUdid(device.udid)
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

const SOURCE_LABELS: Record<string, string> = {
  project_config: 'Project config',
  uploaded_build: 'Uploaded APK/IPA',
  installed_device: 'Detected on device',
  known_package: 'Known launcher',
  project_evidence_default: 'Auto-detected from project',
}

export function ExecutionPage() {
  const { project, refresh: refreshProjects } = useProject()
  const location = useLocation()
  const navigate = useNavigate()

  const [devices, setDevices] = useState<any[]>([])
  const [apps, setApps] = useState<any[]>([])
  const [platform, setPlatform] = useState<'android' | 'ios'>('android')
  const [selectedDeviceUdids, setSelectedDeviceUdids] = useState<string[]>([])
  const [appiumUrl, setAppiumUrl] = useState('http://127.0.0.1:4723')
  const [appPackage, setAppPackage] = useState('')
  const [appActivity, setAppActivity] = useState('')
  const [bundleId, setBundleId] = useState('')
  const [appPath, setAppPath] = useState('')
  const [appConfigSources, setAppConfigSources] = useState<Record<string, string | null>>({})

  // Explicit selection state — always empty on direct page open!
  const [availableScripts, setAvailableScripts] = useState<any[]>([])
  const [availableCases, setAvailableCases] = useState<any[]>([])
  const [selectedCaseIds, setSelectedCaseIds] = useState<string[]>([])
  const [selectedModule, setSelectedModule] = useState('')
  const [caseSearch, setCaseSearch] = useState('')
  const [handoffSource, setHandoffSource] = useState<string | null>(null)

  const [resetStrategy, setResetStrategy] = useState<'clean_run_start' | 'clean_per_journey' | 'preserve_state'>(
    'clean_run_start',
  )
  const [preserveAuthorized, setPreserveAuthorized] = useState(false)
  const [execPlan, setExecPlan] = useState<any | null>(null)
  const [planBusy, setPlanBusy] = useState(false)
  const [preflightByDevice, setPreflightByDevice] = useState<Record<string, any> | null>(null)
  const [batchRuns, setBatchRuns] = useState<
    Array<{ run_id: string; device_udid?: string | null; status?: string; batch_id?: string | null; platform?: string }>
  >([])
  const [activeRuns, setActiveRuns] = useState<any[]>([])
  const [activeBatchId, setActiveBatchId] = useState<string | null>(null)
  const [run, setRun] = useState<any>(null)
  const [detail, setDetail] = useState<any>(null)
  const [logs, setLogs] = useState<string[]>([])
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [artifactModal, setArtifactModal] = useState<any | null>(null)
  const [artifactLoading, setArtifactLoading] = useState(false)
  const [starting, setStarting] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [cancellingRunId, setCancellingRunId] = useState<string | null>(null)
  const [connectivity, setConnectivity] = useState<Record<string, unknown> | null>(null)
  const [connectivityState, setConnectivityState] = useState<'loading' | 'ready' | 'error'>('loading')
  const [connectivityError, setConnectivityError] = useState<string | null>(null)
  const [lastCheckedAt, setLastCheckedAt] = useState<string | null>(null)
  const [smokeBusy, setSmokeBusy] = useState(false)
  const [smokeResult, setSmokeResult] = useState<any | null>(null)
  const [reconnectBusy, setReconnectBusy] = useState(false)
  const [preflightRetryBusy, setPreflightRetryBusy] = useState(false)

  const pendingHandoffRef = useRef<ExecutionHandoffState | null>(null)
  const lastConsumedNonceRef = useRef<number>(0)
  const connectivityAbortRef = useRef<AbortController | null>(null)
  const connectivityReadyRef = useRef(false)

  const openFailLogs = async (caseId: string) => {
    const rid = run?.run_id || detail?.execution?.run_id
    if (!rid) return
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

  const runStatus = String(detail?.execution?.status || run?.status || '').toLowerCase()
  const runId = detail?.execution?.run_id || run?.run_id || ''
  const isRunActive = Boolean(runId) && isActiveRunStatus(runStatus)
  // Parallel execution: form stays editable so Android/iOS can be started on free devices
  // while other runs continue. Only the focused run's Stop/log panel is tied to isRunActive.
  const busyUdids = useMemo(
    () =>
      new Set(
        activeRuns
          .filter((r) => isActiveRunStatus(r?.status) && r?.device_udid)
          .map((r) => String(r.device_udid)),
      ),
    [activeRuns],
  )
  const selectedDevicesBusy = selectedDeviceUdids.filter((u) => busyUdids.has(u))
  const hasPortalActiveRuns = activeRuns.some((r) => isActiveRunStatus(r?.status))

  // Merge scripts + cases into one sequence-ordered selectable catalog
  const selectableItems = useMemo(() => {
    const scriptByCase = new Map<string, any>()
    for (const s of availableScripts) {
      scriptByCase.set(s.case_id, s)
    }
    const items: Array<{
      case_id: string
      module: string
      title: string
      sequence_index: number | null
      readiness_status: string
      has_script: boolean
      syntax_valid: boolean
      manual_only: boolean
      approval_status: string
      eligible: boolean
      blocker_reason: string | null
    }> = []

    const extractBlocker = (sc: any): string | null => {
      if (!sc) return null
      if (sc.readiness_status !== 'Blocked' && sc.readiness_status !== 'Pending Developer ID Implementation') return null
      try {
        const sem = typeof sc.semantic_json === 'string' ? JSON.parse(sc.semantic_json) : sc.semantic_json
        const reasons = sem?.blocked_reasons || sem?.nav_path_reasons || sem?.issues || []
        if (Array.isArray(reasons) && reasons.length > 0) return String(reasons[0])
      } catch {
        /* ignore */
      }
      if (!sc.syntax_valid) return sc.syntax_message || 'Script syntax error'
      if (sc.readiness_status === 'Pending Developer ID Implementation') {
        return 'Pending Developer ID Implementation — missing Automation ID in Figma'
      }
      return 'Blocked — missing Figma locator or unresolved navigation path'
    }

    const seen = new Set<string>()
    for (const tc of availableCases) {
      seen.add(tc.case_id)
      const sc = scriptByCase.get(tc.case_id)
      const manualOnly = Boolean(sc?.manual_only) || /\bmanual\b/i.test(String(tc.automation_tag || ''))
      const readiness =
        sc?.readiness_status ||
        tc.automation_readiness ||
        (tc.has_script ? 'Pending Script Sync' : 'Not Generated')
      const isPendingDevId = readiness === 'Pending Developer ID Implementation'
      const eligible =
        !manualOnly &&
        (tc.approval_status || '').toLowerCase() === 'approved' &&
        readiness !== 'Blocked' &&
        !isPendingDevId
      items.push({
        case_id: tc.case_id,
        module: tc.module || sc?.module || 'General',
        title: tc.title || sc?.case_title || '',
        sequence_index: tc.sequence_index ?? sc?.sequence_index ?? null,
        readiness_status: readiness,
        has_script: Boolean(sc) || Boolean(tc.has_script),
        syntax_valid: sc ? Boolean(sc.syntax_valid) : true,
        manual_only: manualOnly,
        approval_status: tc.approval_status || 'draft',
        eligible,
        blocker_reason: manualOnly ? 'Manual-only case' : extractBlocker(sc),
      })
    }
    for (const sc of availableScripts) {
      if (seen.has(sc.case_id)) continue
      const manualOnly = Boolean(sc.manual_only)
      const isPendingDevId = sc.readiness_status === 'Pending Developer ID Implementation'
      items.push({
        case_id: sc.case_id,
        module: sc.module || 'General',
        title: sc.case_title || '',
        sequence_index: sc.sequence_index ?? null,
        readiness_status: sc.readiness_status || 'Pending Script Sync',
        has_script: true,
        syntax_valid: Boolean(sc.syntax_valid),
        manual_only: manualOnly,
        approval_status: 'approved',
        eligible:
          !manualOnly &&
          Boolean(sc.syntax_valid) &&
          sc.readiness_status !== 'Blocked' &&
          !isPendingDevId,
        blocker_reason: manualOnly ? 'Manual-only case' : extractBlocker(sc),
      })
    }
    return items.sort((a, b) => {
      const aHas = a.sequence_index != null ? 0 : 1
      const bHas = b.sequence_index != null ? 0 : 1
      if (aHas !== bHas) return aHas - bHas
      if ((a.sequence_index ?? 1e9) !== (b.sequence_index ?? 1e9)) {
        return (a.sequence_index ?? 1e9) - (b.sequence_index ?? 1e9)
      }
      return a.case_id.localeCompare(b.case_id)
    })
  }, [availableCases, availableScripts])

  const modules = useMemo(() => {
    const s = new Set<string>()
    for (const item of selectableItems) {
      if (item.module) s.add(item.module)
    }
    return [...s].sort()
  }, [selectableItems])

  const filteredCatalog = useMemo(() => {
    const q = caseSearch.trim().toLowerCase()
    return selectableItems.filter((item) => {
      if (selectedModule && item.module !== selectedModule) return false
      if (!q) return true
      return (
        item.case_id.toLowerCase().includes(q) ||
        item.title.toLowerCase().includes(q) ||
        item.module.toLowerCase().includes(q)
      )
    })
  }, [selectableItems, selectedModule, caseSearch])

  const selectedSet = useMemo(() => new Set(selectedCaseIds), [selectedCaseIds])

  const toggleCaseId = (cid: string) => {
    setSelectedCaseIds((prev) => (prev.includes(cid) ? prev.filter((x) => x !== cid) : [...prev, cid]))
  }

  const selectAllVisibleEligible = () => {
    const eligibleIds = filteredCatalog.filter((i) => i.eligible).map((i) => i.case_id)
    setSelectedCaseIds((prev) => [...new Set([...prev, ...eligibleIds])])
  }

  const clearSelection = () => {
    setSelectedCaseIds([])
    setSelectedModule('')
    setCaseSearch('')
    setHandoffSource(null)
    setExecPlan(null)
    setPreflightByDevice(null)
  }

  const toggleDeviceUdid = (udid: string) => {
    setSelectedDeviceUdids((prev) => (prev.includes(udid) ? prev.filter((x) => x !== udid) : [...prev, udid]))
    // Stale Verify results must not gate a different device selection.
    setSmokeResult((prev: any) => (prev?.device_udid && prev.device_udid !== udid ? null : prev))
  }

  const selectAllConnectedDevices = () => {
    const connected = devices.filter((d) => d.status === 'connected').map((d) => d.udid)
    setSelectedDeviceUdids(connected)
  }

  const loadAppConfig = async (
    plat: 'android' | 'ios',
    opts?: { deviceUdid?: string; buildPath?: string },
  ) => {
    try {
      const cfg = await api.executionAppConfig({
        platform: plat,
        device_udid: opts?.deviceUdid,
        app_build_path: opts?.buildPath,
      })
      setAppPackage(cfg.app_package || '')
      setAppActivity(cfg.app_activity || '')
      // Never display Android package reuse as the iOS Bundle ID.
      const rawBundle = cfg.bundle_id || ''
      const androidPkg = cfg.app_package || project?.app_package || ''
      const collision =
        Boolean((cfg as { android_package_collision?: boolean }).android_package_collision) ||
        (plat === 'ios' && Boolean(rawBundle) && Boolean(androidPkg) && rawBundle === androidPkg)
      setBundleId(plat === 'ios' && collision ? '' : rawBundle)
      setAppConfigSources(cfg.sources || {})
      if (cfg.appium_url) setAppiumUrl(cfg.appium_url)
      // iOS: preferred UDID is only a hint — prefer live connected inventory in refreshConnectivity.
      if (plat === 'ios' && cfg.device_udid) {
        setSelectedDeviceUdids((prev) => (prev.length > 0 ? prev : [cfg.device_udid as string]))
      }
      if (cfg.app_build_path && !opts?.buildPath) setAppPath(cfg.app_build_path)
      return cfg
    } catch {
      return null
    }
  }

  const refreshConnectivity = async (
    plat = platform,
    pkgOverride?: string,
    opts?: { silent?: boolean; force?: boolean; appiumUrl?: string | null; deviceUdid?: string | null },
  ) => {
    if (!opts?.silent && !connectivity) setConnectivityState('loading')
    // Cancel any in-flight probe so Rapid Retry / polling never surfaces raw AbortError noise.
    if (connectivityAbortRef.current) {
      try {
        connectivityAbortRef.current.abort('superseded')
      } catch {
        connectivityAbortRef.current.abort()
      }
    }
    const controller = new AbortController()
    connectivityAbortRef.current = controller
    try {
      const snap = await api.deviceConnectivity({
        platform: plat,
        appium_url: opts?.appiumUrl || appiumUrl,
        app_package: plat === 'android' ? (pkgOverride ?? appPackage) || undefined : undefined,
        force: opts?.force,
        signal: controller.signal,
        timeoutMs: 25_000,
      })
      if (controller.signal.aborted) return null
      setConnectivity(snap)
      setConnectivityState('ready')
      connectivityReadyRef.current = true
      setConnectivityError(null)
      setLastCheckedAt(String((snap as any)?.checked_at || new Date().toISOString()))
      const unifiedDevices = (Array.isArray((snap as any)?.devices) ? (snap as any).devices : []).filter((d: any) =>
        deviceMatchesPlatform(d, plat),
      )
      setDevices(unifiedDevices)
      // Preserve same-platform selection across transient USB drops — never keep cross-platform UDIDs
      setSelectedDeviceUdids((prev) => {
        const platformPrev = prev.filter((udid) =>
          plat === 'android' ? !looksLikeIosUdid(udid) : looksLikeIosUdid(udid) || unifiedDevices.some((d: any) => d.udid === udid),
        )
        const connected = unifiedDevices.filter((d: any) => d.status === 'connected')
        if (platformPrev.length > 0) {
          const stillPresent = platformPrev.filter((udid) => unifiedDevices.some((d: any) => d.udid === udid))
          const stillConnected = stillPresent.filter((udid) => connected.some((d: any) => d.udid === udid))
          if (stillConnected.length > 0) return stillConnected
          // Transient USB drop: keep same-platform selection if still listed (offline/unauthorized)
          if (stillPresent.length > 0) return stillPresent
          if (plat === 'ios' && connected.length > 0) return [connected[0].udid]
          // Never retain a UDID that is not in the current platform inventory (e.g. iPhone on Android)
          return []
        }
        // Prefer app-confirmed devices, but never leave selection empty when exactly one
        // physical device is connected (app_installed may be Unknown right after a run).
        const preferred =
          connected.find((d: any) => !String(d.udid).startsWith('emulator-') && d.app_installed === true) ||
          connected.find((d: any) => d.app_installed === true) ||
          connected.find((d: any) => !String(d.udid).startsWith('emulator-')) ||
          connected[0]
        const hintUdid = plat === 'ios' ? opts?.deviceUdid : undefined
        const hintedConnected = hintUdid
          ? connected.find((d: any) => d.udid === hintUdid)
          : null
        if (hintedConnected) return [hintedConnected.udid]
        if (preferred) return [preferred.udid]
        // Do not auto-select offline "configured/preferred" stubs — user picks a connected device.
        return []
      })
      // Invalidate stale preflight / ADB failure banners once fresh connectivity passes cleanly
      const snapReady = Boolean((snap as any)?.preflight_ready) && String((snap as any)?.runtime_health_state || '') === 'Ready'
      if (snapReady) {
        setError((prev) =>
          prev && /adb|transport|preflight|device health|not found|disconnected|offline|package check/i.test(prev)
            ? null
            : prev,
        )
        setPreflightByDevice((prev) => {
          if (!prev) return prev
          const hasFailed = Object.values(prev).some((pf: any) => pf && pf.ok === false)
          return hasFailed ? null : prev
        })
      }
      // Auto-populate Android package/activity from connected device if still blank
      const connected = unifiedDevices.filter((d: any) => d.status === 'connected')
      if (plat === 'android' && connected.length > 0 && !(pkgOverride ?? appPackage)) {
        await loadAppConfig('android', { deviceUdid: connected[0].udid })
      }
      return snap
    } catch (e: unknown) {
      const msg = String((e as Error)?.message || e || 'Connectivity probe failed')
      const status = Number((e as { status?: number })?.status || 0)
      const superseded =
        status === 499 ||
        /Request superseded|Request cancelled|signal is aborted|aborted without reason/i.test(msg)
      // Silent background polls / superseded probes must not wipe a known-good Ready snapshot.
      if (opts?.silent || superseded) {
        if (!connectivityReadyRef.current) {
          // Still loading first probe — only show a clear timeout, never raw abort text.
          if (!superseded) {
            setConnectivityState('error')
            setConnectivityError(
              /timed out/i.test(msg)
                ? msg
                : 'Connectivity check did not complete. Click Retry Probe.',
            )
          }
        }
        return null
      }
      setConnectivityState('error')
      connectivityReadyRef.current = false
      setConnectivityError(
        /signal is aborted|aborted without reason/i.test(msg)
          ? 'Connectivity check was interrupted. Click Retry Probe — Appium/ADB may still be healthy.'
          : msg,
      )
      return null
    } finally {
      if (connectivityAbortRef.current === controller) connectivityAbortRef.current = null
    }
  }

  const refreshDevices = async (
    plat = platform,
    pkgOverride?: string,
    opts?: { appiumUrl?: string | null; deviceUdid?: string | null },
  ) => {
    setError(null)
    await refreshConnectivity(plat, pkgOverride, { force: true, ...opts })
  }

  const buildExecutionPayload = (extras: Record<string, unknown> = {}) => ({
    platform,
    case_ids: selectedCaseIds.length ? selectedCaseIds : undefined,
    module: !selectedCaseIds.length && selectedModule ? selectedModule : undefined,
    run_all: selectedCaseIds.length === 0 && !selectedModule,
    device_udid: selectedDeviceUdids.length === 1 ? selectedDeviceUdids[0] : undefined,
    device_udids: selectedDeviceUdids.length > 0 ? selectedDeviceUdids : undefined,
    appium_url: appiumUrl || undefined,
    app_package: platform === 'android' ? appPackage || undefined : undefined,
    app_activity: platform === 'android' ? appActivity || undefined : undefined,
    app_build_path: appPath || undefined,
    bundle_id: platform === 'ios' ? bundleId || undefined : undefined,
    reset_strategy: resetStrategy,
    preserve_state_authorized: preserveAuthorized,
    ...extras,
  })

  const onReconnectAndroidDevice = async () => {
    const udid = selectedDeviceUdids[0]
    if (platform !== 'android' || !udid || reconnectBusy || isRunActive) return
    setReconnectBusy(true)
    setError(null)
    try {
      const res = (await api.androidReconnectDevice(udid, {
        app_package: appPackage || undefined,
        timeout_s: 15,
      })) as { recovered?: boolean; message?: string; health?: { ok?: boolean; detail?: string } }
      if (res.recovered || res.health?.ok) {
        setMessage(res.health?.detail || res.message || `Device ${udid} reconnected.`)
        setSmokeResult(null)
        setConnectivityError(null)
        setPreflightByDevice(null)
      } else {
        setError(res.health?.detail || res.message || `Device ${udid} still unavailable.`)
      }
      await refreshConnectivity(platform, undefined, { silent: true, force: true })
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setReconnectBusy(false)
    }
  }

  const onRetryPreflight = async () => {
    if (preflightRetryBusy || isRunActive) return
    setPreflightRetryBusy(true)
    setError(null)
    try {
      const targetKey = selectedDeviceUdids[0] || 'default'
      const pf = await api.preflightRetry(buildExecutionPayload())
      setPreflightByDevice({ [targetKey]: pf })
      if ((pf as { ok?: boolean }).ok) {
        setMessage('Device check and preflight passed.')
        setConnectivityError(null)
        await refreshConnectivity(platform, undefined, { silent: true, force: true })
      } else {
        const checks = ((pf as { checks?: { name: string; detail?: string }[] }).checks || [])
          .filter((c) => !c || (c as { ok?: boolean }).ok === false)
          .map((c) => `${(c as { name: string }).name}: ${(c as { detail?: string }).detail || 'failed'}`)
        setError(checks.join(' · ') || 'Device check still failing — see checks below.')
        await refreshConnectivity(platform, undefined, { silent: true, force: true })
      }
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setPreflightRetryBusy(false)
    }
  }

  const runRuntimeSmokeCheck = async () => {
    if (smokeBusy || isRunActive) return
    setSmokeBusy(true)
    setError(null)
    try {
      const res = await api.executionSmokeTest(
        {
          platform,
          device_udid: selectedDeviceUdids[0] || undefined,
          appium_url: appiumUrl || undefined,
          app_package: platform === 'android' ? appPackage || undefined : undefined,
          app_activity: platform === 'android' ? appActivity || undefined : undefined,
          bundle_id: platform === 'ios' ? bundleId || undefined : undefined,
          app_path: appPath || undefined,
        },
        1,
      )
      setSmokeResult(res)
      if (res.ok && platform === 'ios' && res.bundle_id) {
        setBundleId(String(res.bundle_id))
        setAppConfigSources((prev) => ({ ...prev, bundle_id: 'project_config' }))
      }
      if (!res.ok) setError(res.detail || 'Real-device smoke session probe failed.')
      else setMessage(res.detail || 'Real-device session smoke check passed.')
    } catch (e: unknown) {
      setError(String((e as Error)?.message || e))
    } finally {
      setSmokeBusy(false)
    }
  }

  const refreshActiveRuns = async () => {
    try {
      const res = await api.activeExecutions(true)
      const items = Array.isArray(res?.items) ? res.items : []
      setActiveRuns(items)
      return items
    } catch {
      return null
    }
  }

  const hydrateActiveRun = async () => {
    try {
      const items = (await refreshActiveRuns()) || []
      // Prefer a run matching the current platform/project when focusing the detail pane.
      const preferred =
        items.find((r: any) => r?.project_id === project?.id && String(r?.platform || '').toLowerCase() === platform) ||
        items.find((r: any) => r?.project_id === project?.id) ||
        items[0]
      if (!preferred?.run_id) return
      if (!run?.run_id || isActiveRunStatus(preferred.status)) {
        setRun(preferred)
        const d = await api.execution(preferred.run_id)
        applyExecutionDetail(d, setDetail, setRun, setLogs)
        if (preferred.batch_id) setActiveBatchId(String(preferred.batch_id))
      }
    } catch {
      /* ignore */
    }
  }

  const formatElapsed = (seconds?: number | null) => {
    const s = Math.max(0, Math.floor(Number(seconds) || 0))
    const m = Math.floor(s / 60)
    const rem = s % 60
    return m > 0 ? `${m}m ${rem}s` : `${rem}s`
  }

  const stopActiveRun = async (targetRunId: string) => {
    if (!targetRunId || cancellingRunId) return
    setCancellingRunId(targetRunId)
    try {
      const execution = await api.cancelExecution(targetRunId)
      if (runId === targetRunId) {
        setRun(execution)
        setDetail((prev: any) =>
          prev ? { ...prev, execution } : { execution, results: prev?.results || [], progress: prev?.progress || {} },
        )
      }
      setMessage(`Stop requested for ${targetRunId}.`)
      await refreshActiveRuns()
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setCancellingRunId(null)
    }
  }

  // Capture explicit one-time execution handoff passed via router state from Test Cases or Scripts
  useEffect(() => {
    const rawState = (location.state as { executionHandoff?: ExecutionHandoffState } | null)?.executionHandoff
    if (!rawState || !project) return
    if (rawState.projectId !== project.id) {
      // Drop stale cross-project handoff silently
      navigate('/execution', { replace: true, state: null })
      return
    }
    if (rawState.nonce === lastConsumedNonceRef.current) return
    lastConsumedNonceRef.current = rawState.nonce
    pendingHandoffRef.current = rawState
    if (rawState.platform && rawState.platform !== platform) {
      setPlatform(rawState.platform)
    } else {
      setSelectedCaseIds(rawState.caseIds || [])
      setSelectedModule(rawState.module || '')
      setHandoffSource(rawState.source === 'scripts' ? 'Scripts' : 'Test Cases')
      if (rawState.summaryMessage) setMessage(rawState.summaryMessage)
      pendingHandoffRef.current = null
    }
    // Clear navigation state so refreshing /execution opens clean without stale filters
    navigate('/execution', { replace: true, state: null })
  }, [location.state, project?.id])

  // Strict state reset & reload whenever project or platform changes — ZERO stale leakage!
  useEffect(() => {
    if (!project?.id) return
    const pending =
      pendingHandoffRef.current &&
      pendingHandoffRef.current.projectId === project.id &&
      pendingHandoffRef.current.platform === platform
        ? pendingHandoffRef.current
        : null

    if (pending) {
      setSelectedCaseIds(pending.caseIds || [])
      setSelectedModule(pending.module || '')
      setHandoffSource(pending.source === 'scripts' ? 'Scripts' : 'Test Cases')
      setMessage(pending.summaryMessage || null)
      pendingHandoffRef.current = null
    } else {
      // Direct open or project/platform switch: start clean with ZERO stale case/module filters
      setSelectedCaseIds([])
      setSelectedModule('')
      setHandoffSource(null)
      setMessage(null)
    }

    setCaseSearch('')
    setExecPlan(null)
    setPreflightByDevice(null)
    setSelectedDeviceUdids([])
    setDevices([])
    setConnectivity(null)
    setConnectivityState('loading')
    setConnectivityError(null)
    connectivityReadyRef.current = false
    if (connectivityAbortRef.current) {
      try {
        connectivityAbortRef.current.abort('cancelled')
      } catch {
        connectivityAbortRef.current.abort()
      }
      connectivityAbortRef.current = null
    }
    // Do NOT clear activeRuns / focused run on platform switch — parallel workers keep running.
    // Only reset form selection + connectivity for the new platform target.
    setBatchRuns((prev) => prev.filter((br) => isActiveRunStatus(br.status)))
    setError(null)
    setAppPath('')
    setAppPackage('')
    setAppActivity('')
    setBundleId('')
    setAppConfigSources({})
    // Reset Appium URL to platform default until loadAppConfig resolves (avoid iOS Tailscale URL on Android).
    setAppiumUrl(platform === 'android' ? DEFAULT_ANDROID_APPIUM_URL : '')

    let cancelled = false
    const bootstrap = async () => {
      // Fire connectivity probe immediately so ADB/Appium/Devices never wait on script/case loading
      const cfgPromise = loadAppConfig(platform)
      cfgPromise.then((cfg) => {
        if (!cancelled) {
          // Always apply platform-resolved Appium URL (Android local vs iOS remote).
          if (cfg?.appium_url) setAppiumUrl(cfg.appium_url)
          else if (platform === 'android') setAppiumUrl(DEFAULT_ANDROID_APPIUM_URL)
          refreshDevices(platform, cfg?.app_package || undefined, {
            appiumUrl: cfg?.appium_url || (platform === 'android' ? DEFAULT_ANDROID_APPIUM_URL : undefined),
            deviceUdid: platform === 'ios' ? cfg?.device_udid : undefined,
          }).catch((e) =>
            setError(String(e.message || e)),
          )
        }
      })

      // Catalog load is retryable and independent per source. Never wipe a previously good
      // list on timeout/contention (common right after a device run). Empty catalog ⇒ Start disabled.
      const loadWithRetry = async <T,>(
        label: string,
        loader: () => Promise<T>,
        apply: (value: T) => void,
      ) => {
        let lastErr: unknown = null
        for (let attempt = 0; attempt < 3; attempt++) {
          if (cancelled) return
          try {
            const value = await loader()
            if (!cancelled) {
              apply(value)
              setError((prev) =>
                prev && new RegExp(`Failed to load ${label}`, 'i').test(prev) ? null : prev,
              )
            }
            return
          } catch (e) {
            lastErr = e
            await new Promise((r) => setTimeout(r, 1500 * (attempt + 1)))
          }
        }
        if (!cancelled && lastErr) {
          setError(
            `Failed to load ${label} (kept previous list if any): ${String((lastErr as Error)?.message || lastErr)}`,
          )
        }
      }
      void loadWithRetry('test cases', () => api.testCases({ page: 1, page_size: 500 }), (tcResp) =>
        setAvailableCases(tcResp?.items || []),
      )
      void loadWithRetry('scripts', () => api.scripts({ platform }), (scriptRows) =>
        setAvailableScripts(scriptRows || []),
      )

      Promise.all([
        api.apps().catch(() => ({ items: [] })),
        api.executionApps().catch(() => ({ items: [] })),
      ]).then(([appList, execApps]) => {
        if (cancelled) return
        const mergedApps: any[] = [...(appList.items || [])]
        const seen = new Set(mergedApps.map((p: any) => p.path))
        for (const item of execApps.items || []) {
          if (!seen.has(item.path)) {
            mergedApps.push({ name: item.filename, path: item.path })
            seen.add(item.path)
          }
        }
        setApps(mergedApps)
      })

      await hydrateActiveRun()
    }
    bootstrap()
    return () => {
      cancelled = true
    }
  }, [project?.id, platform])

  // Lightweight background connectivity polling — paused while focused run is active.
  // Interval > probe timeout so polls do not stack AbortControllers under slow ADB.
  useEffect(() => {
    if (!project?.id || isRunActive) return
    const timer = window.setInterval(() => {
      if (document.visibilityState !== 'visible') return
      refreshConnectivity(platform, appPackage || undefined, { silent: true })
    }, 20000)
    return () => window.clearInterval(timer)
  }, [project?.id, platform, appPackage, appiumUrl, isRunActive])

  // After a focused run finishes: refresh connectivity (re-select device) AND reload
  // scripts/cases. Post-run SQLite contention often times out the catalog GETs; wiping
  // them left Start disabled with "0 execution-eligible cases".
  const prevRunActiveRef = useRef(false)
  useEffect(() => {
    const wasActive = prevRunActiveRef.current
    prevRunActiveRef.current = isRunActive
    if (!wasActive || isRunActive || !project?.id) return
    void refreshConnectivity(platform, appPackage || undefined, { silent: true })
    const reloadCatalog = async () => {
      for (let attempt = 0; attempt < 3; attempt++) {
        try {
          const [tcResp, scriptRows] = await Promise.all([
            api.testCases({ page: 1, page_size: 500 }),
            api.scripts({ platform }),
          ])
          setAvailableCases(tcResp?.items || [])
          setAvailableScripts(scriptRows || [])
          setError((prev) =>
            prev && /Failed to load (test cases|scripts)/i.test(prev) ? null : prev,
          )
          return
        } catch {
          await new Promise((r) => setTimeout(r, 1500 * (attempt + 1)))
        }
      }
    }
    void reloadCatalog()
  }, [isRunActive, project?.id, platform, appPackage])

  // Lightweight active-runs snapshot (4s) — independent of selected platform/project form state
  useEffect(() => {
    if (!project?.id) return
    let cancelled = false
    const tick = () => {
      if (document.visibilityState !== 'visible') return
      refreshActiveRuns().then((items) => {
        if (cancelled || !items) return
        setBatchRuns((prev) => {
          if (!prev.length) return prev
          const byId = new Map(items.map((r: any) => [r.run_id, r]))
          return prev.map((br) => {
            const live = byId.get(br.run_id)
            return live ? { ...br, status: live.status, device_udid: live.device_udid ?? br.device_udid } : br
          })
        })
      })
    }
    tick()
    const timer = window.setInterval(tick, 4000)
    return () => {
      cancelled = true
      window.clearInterval(timer)
    }
  }, [project?.id])

  // Stream live execution logs via WebSocket + 2s polling
  useEffect(() => {
    if (!run?.run_id) return
    const wsProto = window.location.protocol === 'https:' ? 'wss' : 'ws'
    const ws = new WebSocket(`${wsProto}://${window.location.host}/api/ws/execution/${run.run_id}`)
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

  const previewExecutionPlan = async () => {
    setPlanBusy(true)
    setError(null)
    setMessage(null)
    try {
      const plan = await api.buildExecutionPlan({
        platform,
        case_ids: selectedCaseIds.length ? selectedCaseIds : undefined,
        module: !selectedCaseIds.length && selectedModule ? selectedModule : undefined,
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

  const switchToBatchRun = async (targetRunId: string) => {
    try {
      const d = await api.execution(targetRunId)
      setRun(d.execution)
      applyExecutionDetail(d, setDetail, setRun, setLogs)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    }
  }

  // Unified execution flow: auto-generates missing/stale scripts + automatic preflight + multi-device dispatch.
  // Other-platform / other-device runs may already be active — only block when selected UDIDs are busy.
  const startUnified = async () => {
    if (starting) return
    // Recover empty selection when exactly one connected device is available (common after a
    // completed run: selection cleared while connectivity polling was paused).
    let effectiveUdids = selectedDeviceUdids
    if (effectiveUdids.length === 0) {
      const connected = platformDevices.filter((d) => d.status === 'connected')
      const auto =
        connected.find((d) => (platform === 'android' ? !looksLikeIosUdid(d.udid) : true)) ||
        connected[0]
      if (auto?.udid) {
        effectiveUdids = [auto.udid]
        setSelectedDeviceUdids(effectiveUdids)
      }
    }
    const busySelected = effectiveUdids.filter((udid) =>
      activeRuns.some(
        (r) =>
          String(r.device_udid || '') === udid &&
          isActiveRunStatus(r.status) &&
          String(r.platform || '').toLowerCase() === platform,
      ),
    )
    if (busySelected.length) {
      setError(
        `Selected device(s) already have an active run: ${busySelected.join(', ')}. Stop that run or choose another device.`,
      )
      return
    }
    setStarting(true)
    setMessage(null)
    setError(null)
    try {
      const platformUdids = effectiveUdids.filter((udid) =>
        platform === 'android' ? !looksLikeIosUdid(udid) : true,
      )
      if (platform === 'android' && platformUdids.length === 0) {
        setError(
          effectiveUdids.some(looksLikeIosUdid)
            ? 'Selected device is an iPhone UDID. Switch stayed on Android — select the connected Android serial (e.g. from ADB) before Start Execution.'
            : 'Select at least one connected Android device before starting execution.',
        )
        return
      }
      const reqBase = {
        platform,
        case_ids: selectedCaseIds.length ? selectedCaseIds : undefined,
        module: !selectedCaseIds.length && selectedModule ? selectedModule : undefined,
        run_all: selectedCaseIds.length === 0 && !selectedModule,
        device_udid: platformUdids.length === 1 ? platformUdids[0] : undefined,
        device_udids: platformUdids.length > 0 ? platformUdids : undefined,
        appium_url: (platform === 'android' ? appiumUrl || DEFAULT_ANDROID_APPIUM_URL : appiumUrl) || undefined,
        app_package: platform === 'android' ? appPackage || undefined : undefined,
        app_activity: platform === 'android' ? appActivity || undefined : undefined,
        app_build_path: appPath || undefined,
        bundle_id: platform === 'ios' ? bundleId || undefined : undefined,
        reset_strategy: resetStrategy,
        preserve_state_authorized: preserveAuthorized,
        auto_generate_scripts: true,
      }

      // Step 1: Automatic preflight & script preparation preview (never launches device)
      const preview = await api.startUnifiedExecution({ ...reqBase, authorize_device: false })
      setPreflightByDevice(preview.preflight_by_device || null)
      if (preview.app_config) {
        if (!appPackage && preview.app_config.app_package) setAppPackage(preview.app_config.app_package)
        if (!appActivity && preview.app_config.app_activity) setAppActivity(preview.app_config.app_activity)
        const previewBundle = preview.app_config.bundle_id || ''
        const previewAndroid = preview.app_config.app_package || appPackage || project?.app_package || ''
        const previewCollision =
          Boolean(preview.app_config.android_package_collision) ||
          (platform === 'ios' && Boolean(previewBundle) && Boolean(previewAndroid) && previewBundle === previewAndroid)
        if (!bundleId && previewBundle && !previewCollision) setBundleId(previewBundle)
        if (platform === 'ios' && previewCollision) setBundleId('')
      }

      const plan = preview.plan || {}
      if (!plan.executable_count) {
        setMessage(
          `Execution plan ready: 0 executable scripts (${plan.blocked_count || 0} blocked, ` +
            `${preview.handoff?.excluded_manual_count || 0} manual-only excluded).`,
        )
        return
      }
      if (!preview.preflight_ok) {
        const failedChecks: string[] = []
        const byDev = preview.preflight_by_device || {}
        for (const pf of Object.values(byDev) as any[]) {
          for (const c of pf?.checks || []) {
            if (c?.ok === true) continue
            const rem = c?.remediation ? ` Remediation: ${c.remediation}` : ''
            failedChecks.push(`${c?.name || 'Check'}: ${c?.detail || 'failed'}${rem}`)
          }
        }
        const detail =
          failedChecks.length > 0
            ? failedChecks.slice(0, 3).join(' · ')
            : preview.message || 'one or more preflight checks failed'
        setError(
          `Automatic preflight blocked start — ${detail}. Review Preflight Results below.`,
        )
        return
      }

      const targets = (preview.target_devices || []).length
        ? preview.target_devices.join(', ')
        : 'auto-detected device'
      const autoGenNote = preview.handoff?.auto_generated_case_ids?.length
        ? `\n• Auto-generated/refreshed scripts: ${preview.handoff.auto_generated_case_ids.length}`
        : ''
      const manualNote = preview.handoff?.excluded_manual_count
        ? `\n• Manual-only excluded: ${preview.handoff.excluded_manual_count}`
        : ''
      const iosSessionNote =
        platform === 'ios'
          ? '\n• XCUITest/WDA session will be verified automatically on start (manual Verify is optional).'
          : ''
      const ok = window.confirm(
        `Start unified ${platform.toUpperCase()} Appium Python execution?\n` +
          `• Target device(s): ${targets}\n` +
          `• App: ${preview.app_config?.app_package || preview.app_config?.bundle_id || '(default)'}\n` +
          `• Executable scripts: ${plan.executable_count} (${plan.blocked_count || 0} blocked skipped)` +
          autoGenNote +
          manualNote +
          iosSessionNote +
          `\n• Locators validated automatically during execution.`,
      )
      if (!ok) {
        setMessage('Execution cancelled before device launch.')
        return
      }

      // Step 2: Authorized unified launch. For iOS the backend opens a real XCUITest/WDA
      // session smoke as part of start — no separate manual Verify hard-gate.
      if (platform === 'ios') {
        setError(null)
        setMessage(
          `Verifying XCUITest/WDA session on ${selectedDeviceUdids[0] || 'selected iPhone'} before execution…`,
        )
      }
      setLogs([])
      const started = await api.startUnifiedExecution({ ...reqBase, authorize_device: true })
      // Clear in-progress verifying banner as soon as the authorize call returns.
      if (platform === 'ios') setMessage(null)
      if (started.run_id) {
        const runsList = Array.isArray(started.runs)
          ? started.runs
          : [{ run_id: started.run_id, status: started.status, platform, batch_id: started.batch_id }]
        setBatchRuns(runsList)
        if (started.batch_id) setActiveBatchId(String(started.batch_id))
        saveWorkflowContext(project?.id, {
          runId: started.run_id,
          deviceUdid: selectedDeviceUdids[0] || '',
        })
        setRun({ run_id: started.run_id, status: started.status, batch_id: started.batch_id })
        // Mark session verified for the selected UDID once authorize start succeeds
        // (backend already ran XCUITest/WDA smoke for iOS).
        if (platform === 'ios' && selectedDeviceUdids[0]) {
          setSmokeResult({
            ok: true,
            platform: 'ios',
            device_udid: selectedDeviceUdids[0],
            detail: 'XCUITest/WDA session verified automatically on Start Execution.',
            runs: [{ duration_s: null }],
          })
        }
        const d = await api.execution(started.run_id)
        applyExecutionDetail(d, setDetail, setRun, setLogs)
        await refreshActiveRuns()
        setMessage(
          runsList.length > 1
            ? `Started simultaneous execution across ${runsList.length} devices (Batch ${started.batch_id}).`
            : `Execution run started: ${started.run_id}`,
        )
      }
    } catch (e: unknown) {
      const raw = String((e as Error).message || e)
      // Never leave a stale "Verifying…" message alongside a red failure.
      setMessage(null)
      const isIosSessionFail =
        platform === 'ios' &&
        /session preflight|xcuitest|wda|runtime session|smoke|bundle|app validation|not installed/i.test(raw)
      if (isIosSessionFail && selectedDeviceUdids[0]) {
        setSmokeResult({
          ok: false,
          platform: 'ios',
          device_udid: selectedDeviceUdids[0],
          detail: raw,
          error: raw,
          runs: [],
        })
        setError(`iOS session verification failed: ${raw}`)
      } else {
        setError(raw)
      }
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
      const inventory = saved.apk_inventory
      if (inventory?.package) {
        setAppPackage(inventory.package)
        setAppConfigSources((prev) => ({ ...prev, app_package: 'uploaded_build' }))
      }
      if (inventory?.launch_activity) {
        setAppActivity(inventory.launch_activity)
        setAppConfigSources((prev) => ({ ...prev, app_activity: 'uploaded_build' }))
      }
      await refreshProjects().catch(() => undefined)
      const summary = inventory
        ? ` · APK static inventory: ${inventory.package || 'package unknown'}${inventory.version_name ? ` v${inventory.version_name}` : ''}${inventory.launch_activity ? ` · Activity: ${inventory.launch_activity}` : ''}, ${inventory.dex_count} DEX, ${inventory.flutter_detected ? 'Flutter detected' : 'Flutter not detected'}`
        : ''
      setMessage(`Uploaded build ${saved.filename} (${Math.round((saved.size_bytes || 0) / 1024)} KB)${summary}`)
    } catch (e: unknown) {
      setError(`APK/IPA upload failed: ${String((e as Error).message || e)}`)
    }
  }

  const saveAppConfigToProject = async () => {
    if (!project) return
    setError(null)
    try {
      await api.updateProject(project.id, {
        app_package: platform === 'android' ? appPackage.trim() : undefined,
        bundle_id: platform === 'ios' ? bundleId.trim() : undefined,
      })
      await refreshProjects()
      setAppConfigSources((prev) => ({
        ...prev,
        ...(platform === 'android' ? { app_package: 'project_config' } : { bundle_id: 'project_config' }),
      }))
      setMessage(`Saved ${platform.toUpperCase()} app identifier to project "${project.name}".`)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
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
  const adbNotApplicable = platform === 'ios' || Boolean((connectivity?.adb as { not_applicable?: boolean } | undefined)?.not_applicable)
  const appiumOk = Boolean(
    platform === 'android'
      ? (connectivity?.appium as { android?: { reachable?: boolean } } | undefined)?.android?.reachable
      : (connectivity?.appium as { ios?: { reachable?: boolean } } | undefined)?.ios?.reachable,
  )
  const driverSummary = String(
    (connectivity as any)?.driver_info?.summary ||
      (platform === 'android'
        ? (connectivity?.appium as { android?: { readable_status?: string } } | undefined)?.android?.readable_status
        : (connectivity?.appium as { ios?: { readable_status?: string } } | undefined)?.ios?.readable_status) ||
      appiumUrl,
  )
  const connectivityDiagnostics: string[] = Array.isArray((connectivity as any)?.diagnostics)
    ? (connectivity as any).diagnostics
    : []

  const approvedCount = selectableItems.filter((i) => i.approval_status.toLowerCase() === 'approved').length
  const eligibleCount = selectableItems.filter((i) => i.eligible).length
  const scriptedCount = selectableItems.filter((i) => i.has_script).length
  const readyCount = selectableItems.filter(
    (i) =>
      i.readiness_status === 'Design Ready / Pending Runtime Validation' ||
      i.readiness_status === 'Ready for Execution' ||
      i.readiness_status === 'Runtime Verified',
  ).length
  const blockedCount = selectableItems.filter((i) => i.readiness_status === 'Blocked' && !i.manual_only).length
  const manualOnlyCount = selectableItems.filter((i) => i.manual_only).length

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
  const selectedConnectedIos = platform === 'ios' && selectedDeviceUdids.some((udid) =>
    devices.some((d) => d.udid === udid && d.status === 'connected'),
  )
  const selectedConfiguredIosDevice = platform === 'ios' && Boolean(
    selectedDeviceUdids[0] &&
      devices.some((d) => d.udid === selectedDeviceUdids[0] && d.status === 'configured') &&
      !selectedConnectedIos,
  )
  const iosSessionVerified = platform === 'ios' && Boolean(
    smokeResult?.ok && smokeResult?.platform === 'ios' && smokeResult?.device_udid === selectedDeviceUdids[0],
  )
  const execModeSummary = String(
    (connectivity as any)?.execution_mode?.summary || 'Local USB & multi-device execution supported',
  )

  const platformDevices = useMemo(
    () => devices.filter((d) => deviceMatchesPlatform(d, platform)),
    [devices, platform],
  )
  const selectedPrimaryDevice = useMemo(() => {
    const selected = platformDevices.find((d) => selectedDeviceUdids.includes(d.udid))
    if (selected) return selected
    if (connectivityState !== 'ready') return null
    return platformDevices.find((d) => d.status === 'connected') || null
  }, [platformDevices, selectedDeviceUdids, connectivityState])
  const selectedDevHealth = (selectedPrimaryDevice as any)?.health || null
  const runtimeHealthState = String(
    isRunActive
      ? (logs.some((l) => l.includes('[RECOVERY]')) ? 'Recovering' : 'Executing')
      : detail?.execution?.error_infra > 0 && detail?.execution?.passed === 0 && detail?.execution?.failed === 0
        ? 'Recovery Failed'
        : connectivityState === 'loading'
          ? 'Checking'
          : connectivityState === 'error'
            ? 'Appium Unavailable'
            : smokeResult && smokeResult.ok === false
              ? 'Session Initialization Failed'
              : iosSessionVerified
                ? 'XCUITest Session Verified'
              : (connectivity as any)?.runtime_health_state || (connectedCount > 0 && appiumOk ? 'Ready' : 'Device Disconnected'),
  )
  // Android keeps hard device-health gates. iOS session smoke is performed on Start
  // (not a connectivity-tile hard block) so pending/unknown WDA must not disable Start.
  const mandatoryPreflightBlocked =
    platform === 'android' &&
    connectivityState === 'ready' &&
    Boolean(connectivity) &&
    ((connectivity as any)?.preflight_ready === false || (selectedDevHealth && selectedDevHealth.ok === false))

  // iOS: do NOT hard-gate Start on a prior manual Verify. Backend opens a real
  // XCUITest/WDA session as part of authorized start and returns the actual error.
  // Parallel runs: never block Start solely because another device/platform is running.
  const startDisabledReason = starting
    ? 'Preparing execution and running preflight checks…'
    : selectedDevicesBusy.length > 0
      ? `Selected device(s) already busy: ${selectedDevicesBusy.join(', ')}. Stop that run or pick another device.`
      : connectivityState === 'error'
        ? `Connectivity check failed: ${connectivityError || 'backend unreachable'}`
        : platform === 'android' && connectivityState === 'ready' && !adbOk
          ? 'ADB executable not found on PATH.'
          : connectivityState === 'ready' && !appiumOk
            ? `Appium server is offline at ${appiumUrl}. Start Appium first.`
            : platform === 'ios' && connectivityState === 'ready' && !selectedConnectedIos
              ? selectedDeviceUdids[0]
                ? 'Selected iPhone is not connected. Select a connected iPhone in the device list.'
                : 'Select a connected iPhone in the device list before Start Execution. XCUITest/WDA session verification runs automatically on start.'
              : connectivityState === 'ready' && connectedCount === 0 && platform !== 'ios'
              ? 'No connected devices detected. Connect a USB device with USB debugging enabled.'
              : mandatoryPreflightBlocked
                ? String(selectedDevHealth?.detail || connectivityDiagnostics[0] || 'Mandatory runtime health check failed.')
                : platform === 'ios' && !String(bundleId || '').trim()
                  ? 'iOS Bundle ID is required. Enter the verified iOS bundle identifier (not the Android package) before Start Execution.'
                : eligibleCount === 0
                  ? '0 execution-eligible cases. Resolve blocked scripts or generate missing scripts first.'
                  : selectedDeviceUdids.length === 0 &&
                      platformDevices.filter((d) => d.status === 'connected').length === 0
                    ? 'Select at least one connected device before starting execution.'
                  : null

  const progressCurrent = detail?.progress?.completed ?? detail?.progress?.current ?? 0
  const progressTotal = detail?.execution?.total || 0
  const progressPct = progressTotal > 0 ? Math.round((progressCurrent / progressTotal) * 100) : 0

  return (
    <div className="space-y-6">
      {hasPortalActiveRuns && (
        <SectionCard
          title={`Active Parallel Runs (${activeRuns.filter((r) => isActiveRunStatus(r?.status)).length})`}
          subtitle="Independent workers — switching platform, page, or project does not stop these runs. Device-level lock only."
          actions={
            activeBatchId ? <ExecutionDownloadActions batchId={activeBatchId} /> : null
          }
        >
          <div className="space-y-2">
            {activeRuns
              .filter((r) => isActiveRunStatus(r?.status))
              .map((r) => (
                <div
                  key={r.run_id}
                  className={cn(
                    'flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-slate-50/70 px-3 py-2.5 dark:bg-slate-900/40',
                    r.run_id === runId && 'border-accent/50 ring-1 ring-accent/30',
                  )}
                >
                  <button
                    type="button"
                    className="min-w-0 flex-1 text-left"
                    onClick={() => switchToBatchRun(r.run_id)}
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge className={statusBadge(r.status)}>{String(r.platform || '').toUpperCase()}</Badge>
                      <Badge className={statusBadge(r.status)}>{r.status}</Badge>
                      <span className="truncate text-sm font-semibold">{r.device_name || r.device_udid || 'device'}</span>
                      <span className="font-mono text-[11px] text-muted">{r.run_id}</span>
                    </div>
                    <div className="mt-1 flex flex-wrap gap-3 text-[11px] text-muted">
                      <span>
                        Progress {r.completed ?? 0}/{r.total ?? 0}
                        {typeof r.progress_pct === 'number' ? ` (${r.progress_pct}%)` : ''}
                      </span>
                      <span>Elapsed {formatElapsed(r.elapsed_s)}</span>
                      {r.current_case ? <span>Case {r.current_case}</span> : null}
                      {r.slot_port ? <span>Port {r.slot_port}</span> : null}
                    </div>
                  </button>
                  <Button
                    size="sm"
                    variant="danger"
                    onClick={() => stopActiveRun(r.run_id)}
                    disabled={cancellingRunId === r.run_id || Boolean(r.cancel_requested)}
                  >
                    <Square className="h-3.5 w-3.5" />
                    {cancellingRunId === r.run_id || r.cancel_requested ? 'Stopping…' : 'Stop'}
                  </Button>
                </div>
              ))}
          </div>
        </SectionCard>
      )}

      <PageHeader
        title="Automation Execution"
        subtitle={
          <>
            Unified Appium Python execution for{' '}
            <span className="font-semibold text-navy-950 dark:text-white">{project?.name}</span> · parallel
            Android/iOS and multi-device runs with device-level locks, live logs, and per-run + consolidated reports.
          </>
        }
        badge={
          hasPortalActiveRuns ? (
            <Badge className="bg-blue-50 text-blue-800 dark:bg-blue-950/40 dark:text-blue-200">
              {activeRuns.filter((r) => isActiveRunStatus(r?.status)).length} active run(s)
            </Badge>
          ) : runId ? (
            <Badge className={statusBadge(runStatus || 'queued')}>Run: {runStatus || 'queued'}</Badge>
          ) : null
        }
        actions={
          <>
            <ClearModuleDataButton module="automation_execution" />
            <div className="inline-flex rounded-lg border border-border bg-surface p-0.5 text-xs">
              <button
                type="button"
                onClick={() => {
                  setSmokeResult(null)
                  setSelectedDeviceUdids([])
                  setDevices([])
                  setConnectivity(null)
                  setConnectivityState('loading')
                  setConnectivityError(null)
                  setPreflightByDevice(null)
                  // Keep activeRuns / batchRuns — parallel workers continue while switching platforms.
                  setError(null)
                  setMessage(null)
                  setAppiumUrl(DEFAULT_ANDROID_APPIUM_URL)
                  setPlatform('android')
                }}
                className={cn(
                  'rounded-md px-3 py-1.5 font-semibold transition',
                  platform === 'android' ? 'bg-navy-900 text-white dark:bg-accent' : 'text-muted hover:text-navy-950',
                )}
              >
                Android
              </button>
              <button
                type="button"
                onClick={() => {
                  setSmokeResult(null)
                  setSelectedDeviceUdids([])
                  setDevices([])
                  setConnectivity(null)
                  setConnectivityState('loading')
                  setConnectivityError(null)
                  setPreflightByDevice(null)
                  setError(null)
                  setMessage(null)
                  setAppiumUrl('')
                  setPlatform('ios')
                }}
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
      {connectivityState === 'error' && connectivityError && (
        <AlertBanner
          tone="error"
          title="Device / Appium connectivity check failed"
          message={connectivityError}
          action={
            <Button size="sm" variant="secondary" onClick={() => refreshDevices()}>
              Retry Probe
            </Button>
          }
        />
      )}
      {connectivityState === 'ready' && connectivityDiagnostics.length > 0 && (
        <AlertBanner
          tone="warning"
          title="Connectivity diagnostics"
          message={connectivityDiagnostics.join(' · ')}
        />
      )}
      {message && <AlertBanner tone="info" message={message} />}

      {/* Connectivity KPI Cards */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <KpiCard
          label={adbNotApplicable ? 'ADB Bridge (Android only)' : 'ADB Bridge'}
          value={
            connectivityState === 'error'
              ? 'Error'
              : adbNotApplicable
                ? 'Not Applicable'
                : connectivity
                ? adbOk
                  ? 'Available'
                  : 'Missing'
                : 'Checking…'
          }
          hint={
            connectivityState === 'error'
              ? connectivityError || 'Probe failed'
              : String((connectivity?.adb as { detail?: string } | undefined)?.detail || (adbNotApplicable ? 'iOS uses XCUITest/WDA on the remote Mac.' : 'Read-only ADB probe'))
          }
          tone={adbNotApplicable ? 'default' : connectivityState === 'error' ? 'fail' : connectivity ? (adbOk ? 'pass' : 'fail') : 'default'}
          icon={<Terminal className="h-4 w-4" />}
        />
        <KpiCard
          label="Appium Server"
          value={
            connectivityState === 'error'
              ? 'Error'
              : connectivity
                ? appiumOk
                  ? 'Reachable'
                  : 'Offline'
                : 'Checking…'
          }
          hint={connectivityState === 'error' ? connectivityError || 'Probe failed' : driverSummary}
          tone={connectivityState === 'error' ? 'fail' : connectivity ? (appiumOk ? 'pass' : 'blocked') : 'default'}
          icon={<Wifi className="h-4 w-4" />}
        />
        <KpiCard
          label={platform === 'ios' ? 'Connected / Configured iPhones' : 'Connected Devices'}
          value={`${connectedCount}/${totalDeviceCount}`}
          hint={lastCheckedAt ? `${execModeSummary}` : execModeSummary}
          tone={connectedCount > 0 ? 'pass' : 'default'}
          icon={<Smartphone className="h-4 w-4" />}
        />
        <KpiCard
          label="Selected Scope"
          value={
            selectedCaseIds.length > 0
              ? `${selectedCaseIds.length} Case(s)`
              : selectedModule
                ? selectedModule
                : 'Full Eligible Suite'
          }
          hint={
            handoffSource
              ? `Passed directly from ${handoffSource}`
              : `${eligibleCount} eligible · ${workersLabel}`
          }
          tone={selectedCaseIds.length > 0 ? 'accent' : 'default'}
          icon={<Cpu className="h-4 w-4" />}
        />
      </div>

      {/* Production Runtime Health & Preflight Status Gate (Task 11) */}
      <SectionCard
        title="Runtime Infrastructure Health"
        subtitle={`Live Appium, driver, ADB & device readiness · Last checked ${lastCheckedAt ? new Date(lastCheckedAt).toLocaleTimeString() : 'checking…'}`}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Badge className={statusBadge(runtimeHealthState)}>{runtimeHealthState}</Badge>
            {platform === 'android' && selectedDeviceUdids[0] && (
              <Button
                size="sm"
                variant="secondary"
                disabled={ reconnectBusy}
                onClick={onReconnectAndroidDevice}
                title="Wait for USB/ADB to recover on the selected device (does not restart adb server)"
              >
                {reconnectBusy ? 'Reconnecting…' : 'Reconnect Device'}
              </Button>
            )}
            <Button
              size="sm"
              variant="secondary"
              disabled={ preflightRetryBusy}
              onClick={onRetryPreflight}
              title="Run fresh serialized device health & preflight check (preserves selected device, tests & plan)"
            >
              {preflightRetryBusy ? 'Checking…' : 'Retry Device Check'}
            </Button>
            <Button
              size="sm"
              variant="secondary"
              disabled={ smokeBusy || !appiumOk || (platform === 'android' ? connectedCount === 0 : !selectedDeviceUdids[0])}
              onClick={runRuntimeSmokeCheck}
              title="Run a non-destructive real Appium session smoke probe on the selected device"
            >
              <ShieldCheck className="h-3.5 w-3.5" />
              {smokeBusy ? 'Probing Session…' : 'Verify Appium Session'}
            </Button>
          </div>
        }
      >
        <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-2.5 text-xs">
          <div className="rounded-lg border border-border bg-surface p-2.5 space-y-0.5">
            <div className="text-[11px] text-muted">Appium Server</div>
            <div className="font-semibold">{appiumOk ? 'Reachable' : 'Offline'}</div>
            <div className="text-[11px] text-muted truncate" title={driverSummary}>{driverSummary}</div>
          </div>
          <div className="rounded-lg border border-border bg-surface p-2.5 space-y-0.5">
            <div className="text-[11px] text-muted">Platform Driver</div>
            <div className="font-semibold">{String((connectivity as any)?.driver_info?.driver || (platform === 'android' ? 'UiAutomator2' : 'XCUITest'))}</div>
            <div className="text-[11px] text-muted truncate">{(connectivity as any)?.driver_info?.version ? `Server v${(connectivity as any).driver_info.version}` : 'Auto-discovered'}</div>
          </div>
          <div className="rounded-lg border border-border bg-surface p-2.5 space-y-0.5">
                <div className="text-[11px] text-muted">{platform === 'ios' ? 'iPhone Target' : 'Device & USB Auth'}</div>
            <div className="font-semibold">
              {platform === 'ios'
                ? (iosSessionVerified ? 'Session Verified' : selectedConfiguredIosDevice ? 'Configured — unverified' : selectedPrimaryDevice?.status || 'None')
                : selectedPrimaryDevice ? (selectedPrimaryDevice.status === 'connected' ? 'Online & Authorized' : selectedPrimaryDevice.status) : 'None'}
            </div>
            <div className="text-[11px] text-muted font-mono truncate">{selectedPrimaryDevice?.udid || '—'}</div>
          </div>
          <div className="rounded-lg border border-border bg-surface p-2.5 space-y-0.5">
            <div className="text-[11px] text-muted">{platform === 'ios' ? 'XCUITest / WDA' : 'Screen & ADB Shell'}</div>
            <div className="font-semibold">
              {platform === 'ios'
                ? (iosSessionVerified
                    ? 'Responsive — session verified'
                    : smokeResult && smokeResult.ok === false
                      ? 'Session verification failed'
                      : selectedConnectedIos
                        ? 'Connected — verifies on Start'
                        : 'Pending device selection')
                : selectedDevHealth?.checks?.responsive === false
                ? 'Unresponsive'
                : selectedDevHealth?.checks?.screen_locked === true
                  ? 'Locked'
                  : selectedDevHealth?.ok
                    ? 'Responsive & Unlocked'
                    : selectedDevHealth?.state || (connectedCount > 0 ? 'Checking' : '—')}
            </div>
            <div className="text-[11px] text-muted truncate" title={selectedDevHealth?.detail || ''}>
              {platform === 'ios'
                ? (smokeResult?.detail || 'WDA runs on the remote Mac host')
                : selectedDevHealth?.checks?.adb_conflict ? 'Dual ADB pinned' : (selectedDevHealth?.checks?.awake === false ? 'Asleep' : 'ADB transport OK')}
            </div>
          </div>
          <div className="rounded-lg border border-border bg-surface p-2.5 space-y-0.5">
            <div className="text-[11px] text-muted">Application Availability</div>
            <div className="font-semibold">
              {platform === 'ios' && iosSessionVerified
                ? 'Launched in verified session'
                : selectedPrimaryDevice?.app_installed === true
                  ? 'Installed'
                  : selectedPrimaryDevice?.app_installed === false
                    ? 'Missing'
                    : platform === 'ios'
                      ? 'Unknown until session start'
                      : 'Unchecked'}
            </div>
            <div className="text-[11px] text-muted font-mono truncate" title={appPackage || bundleId || ''}>
              {appPackage || bundleId || 'Configure package'}
            </div>
          </div>
          <div className="rounded-lg border border-border bg-surface p-2.5 space-y-0.5">
            <div className="text-[11px] text-muted">Session Preflight</div>
            <div className="font-semibold">
              {smokeResult
                ? (smokeResult.ok ? `Verified (${smokeResult.runs?.[0]?.duration_s ?? 0}s)` : 'Failed')
                : detail?.execution?.error_infra > 0
                  ? `${detail.execution.error_infra} Infra Error(s)`
                  : platform === 'ios' && selectedConnectedIos
                    ? 'Auto on Start'
                    : (mandatoryPreflightBlocked ? 'Blocked' : 'Ready to Verify')}
            </div>
            <div className="text-[11px] text-muted truncate" title={smokeResult?.detail || selectedDevHealth?.detail || ''}>
              {smokeResult?.detail ||
                (selectedDevHealth?.ok === false
                  ? selectedDevHealth.detail
                  : platform === 'ios'
                    ? 'XCUITest/WDA verified automatically on Start Execution'
                    : 'Click Verify Appium Session')}
            </div>
          </div>
        </div>
      </SectionCard>

      {/* Synchronized Automation Readiness Counts */}
      <div className="grid grid-cols-3 md:grid-cols-6 gap-2.5 text-xs">
        <div className="rounded-xl border border-border bg-surface px-3 py-2">
          <div className="text-[11px] text-muted">Approved</div>
          <div className="text-lg font-semibold tabular-nums">{approvedCount}</div>
        </div>
        <div className="rounded-xl border border-border bg-surface px-3 py-2">
          <div className="text-[11px] text-muted">Automation Eligible</div>
          <div className="text-lg font-semibold tabular-nums text-accent">{eligibleCount}</div>
        </div>
        <div className="rounded-xl border border-border bg-surface px-3 py-2">
          <div className="text-[11px] text-muted">Scripted ({platform.toUpperCase()})</div>
          <div className="text-lg font-semibold tabular-nums">{scriptedCount}</div>
        </div>
        <div className="rounded-xl border border-border bg-surface px-3 py-2">
          <div className="text-[11px] text-muted">Design Ready / Ready</div>
          <div className="text-lg font-semibold tabular-nums text-pass">{readyCount}</div>
        </div>
        <div className="rounded-xl border border-border bg-surface px-3 py-2">
          <div className="text-[11px] text-muted">Blocked</div>
          <div className="text-lg font-semibold tabular-nums text-fail">{blockedCount}</div>
        </div>
        <div className="rounded-xl border border-border bg-surface px-3 py-2">
          <div className="text-[11px] text-muted">Manual-Only</div>
          <div className="text-lg font-semibold tabular-nums text-muted">{manualOnlyCount}</div>
        </div>
      </div>

      {/* Execution Config + Multi-Device Cards */}
      <div className="grid xl:grid-cols-12 gap-4">
        <SectionCard
          className="xl:col-span-8"
          title="Unified Execution Configuration"
          subtitle="Package, launch activity, and connected devices auto-populate per project. Preflight runs automatically when you click Start Execution."
          actions={
            <div className="flex items-center gap-2">
              <Button size="sm" variant="secondary" onClick={saveAppConfigToProject} disabled={false}>
                Save App Config
              </Button>
              <Button size="sm" variant="secondary" onClick={() => refreshDevices()} disabled={false}>
                <RefreshCw className="h-3.5 w-3.5" />
                Refresh Devices
              </Button>
            </div>
          }
        >
          <div className="space-y-4">
            <div className="grid md:grid-cols-2 gap-3">
              <div className="space-y-1">
                <label className="text-xs font-semibold text-muted">Appium Server URL</label>
                <Input value={appiumUrl} onChange={(e) => setAppiumUrl(e.target.value)} disabled={false} />
              </div>
              <div className="space-y-1">
                <label className="text-xs font-semibold text-muted">Clean-State Reset Strategy</label>
                <select
                  aria-label="Clean-state reset strategy"
                  className="h-9 w-full rounded-lg border border-border bg-surface px-3 text-sm disabled:opacity-50"
                  value={resetStrategy}
                  onChange={(e) => setResetStrategy(e.target.value as any)}
                  disabled={false}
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

              {platform === 'android' ? (
                <>
                  <div className="space-y-1">
                    <div className="flex items-center justify-between gap-2">
                      <label className="text-xs font-semibold text-muted">Android App Package</label>
                      {appConfigSources.app_package && (
                        <span className="text-[10px] font-medium text-accent">
                          {SOURCE_LABELS[appConfigSources.app_package] || appConfigSources.app_package}
                        </span>
                      )}
                    </div>
                    <Input
                      value={appPackage}
                      onChange={(e) => setAppPackage(e.target.value)}
                      placeholder="Auto-populated from project, APK, or device"
                      disabled={false}
                    />
                  </div>
                  <div className="space-y-1">
                    <div className="flex items-center justify-between gap-2">
                      <label className="text-xs font-semibold text-muted">Launch Activity</label>
                      {appConfigSources.app_activity && (
                        <span className="text-[10px] font-medium text-accent">
                          {SOURCE_LABELS[appConfigSources.app_activity] || appConfigSources.app_activity}
                        </span>
                      )}
                    </div>
                    <Input
                      value={appActivity}
                      onChange={(e) => setAppActivity(e.target.value)}
                      placeholder="Auto-resolved from APK, device, or package"
                      disabled={false}
                    />
                  </div>
                </>
              ) : (
                <div className="md:col-span-2 space-y-1">
                  <div className="flex items-center justify-between gap-2">
                    <label className="text-xs font-semibold text-muted">iOS Bundle ID</label>
                    {appConfigSources.bundle_id && (
                      <span className="text-[10px] font-medium text-accent">
                        {SOURCE_LABELS[appConfigSources.bundle_id] || appConfigSources.bundle_id}
                      </span>
                    )}
                  </div>
                  <Input
                    value={bundleId}
                    onChange={(e) => setBundleId(e.target.value)}
                    placeholder="Verified iOS bundle ID (not Android package)"
                    disabled={false}
                  />
                  {project?.app_package && bundleId && bundleId === project.app_package && (
                    <p className="text-[11px] text-red-700 dark:text-red-300">
                      This value matches the Android package. iOS requires a separate installed bundle ID.
                    </p>
                  )}
                </div>
              )}

              <div className="md:col-span-2 space-y-1">
                <label className="text-xs font-semibold text-muted">APK / IPA Build (optional)</label>
                <div className="flex gap-2">
                  <select
                    className="h-9 flex-1 rounded-lg border border-border bg-surface px-3 text-sm disabled:opacity-50"
                    value={appPath}
                    onChange={async (e) => {
                      const nextPath = e.target.value
                      setAppPath(nextPath)
                      if (nextPath) await loadAppConfig(platform, { buildPath: nextPath })
                    }}
                    disabled={false}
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
            </div>

            {/* Searchable Case & Module Multi-Select */}
            <div className="rounded-xl border border-border bg-slate-50/50 dark:bg-slate-900/30 p-3.5 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div className="text-xs font-semibold text-navy-950 dark:text-white">
                    Test Cases &amp; Module Selection
                    {handoffSource && (
                      <Badge className="ml-2 bg-blue-50 text-blue-700 border border-blue-200 dark:bg-blue-950/60 dark:text-blue-200">
                        From {handoffSource}
                      </Badge>
                    )}
                  </div>
                  <div className="text-[11px] text-muted">
                    Ordered by approved Figma/DFD sequence · manual-only cases excluded automatically · leave empty to
                    run full eligible suite
                  </div>
                </div>
                <div className="flex items-center gap-1.5">
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={ filteredCatalog.length === 0}
                    onClick={selectAllVisibleEligible}
                  >
                    Select Eligible ({filteredCatalog.filter((i) => i.eligible).length})
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={ (selectedCaseIds.length === 0 && !selectedModule && !caseSearch)}
                    onClick={clearSelection}
                  >
                    Clear Selection
                  </Button>
                </div>
              </div>

              <div className="grid sm:grid-cols-2 gap-2">
                <div className="relative">
                  <Search className="h-3.5 w-3.5 text-muted absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
                  <Input
                    className="h-8 pl-8 text-xs"
                    placeholder="Search Case ID, title, or module…"
                    value={caseSearch}
                    onChange={(e) => setCaseSearch(e.target.value)}
                    disabled={false}
                  />
                </div>
                <select
                  aria-label="Filter cases by module"
                  className="h-8 rounded-lg border border-border bg-surface px-2.5 text-xs disabled:opacity-50"
                  value={selectedModule}
                  onChange={(e) => setSelectedModule(e.target.value)}
                  disabled={false}
                >
                  <option value="">All modules ({modules.length})</option>
                  {modules.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
              </div>

              {selectedCaseIds.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 max-h-20 overflow-y-auto pt-0.5">
                  {selectedCaseIds.map((cid) => (
                    <span
                      key={cid}
                      className="inline-flex items-center gap-1 rounded-full bg-blue-100/80 dark:bg-blue-950/60 border border-blue-200 dark:border-blue-800 px-2 py-0.5 text-[11px] font-mono text-blue-950 dark:text-blue-100"
                    >
                      {cid}
                      <button
                        type="button"
                        disabled={false}
                        onClick={() => toggleCaseId(cid)}
                        aria-label={`Remove ${cid}`}
                        className="hover:text-fail"
                      >
                        <X className="h-3 w-3" />
                      </button>
                    </span>
                  ))}
                </div>
              )}

              <div className="max-h-48 overflow-y-auto rounded-lg border border-border bg-surface divide-y divide-border/60">
                {filteredCatalog.length === 0 ? (
                  <div className="p-3 text-center text-xs text-muted">No matching test cases in {project?.name}.</div>
                ) : (
                  filteredCatalog.map((item) => {
                    const checked = selectedSet.has(item.case_id)
                    return (
                      <label
                        key={item.case_id}
                        className={cn(
                          'flex items-center justify-between gap-2 px-3 py-1.5 text-xs cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-900/40',
                          checked && 'bg-blue-50/50 dark:bg-blue-950/20',
                          !item.eligible && 'opacity-60',
                        )}
                      >
                        <div className="flex items-center gap-2 min-w-0">
                          <input
                            type="checkbox"
                            checked={checked}
                            disabled={ !item.eligible}
                            onChange={() => toggleCaseId(item.case_id)}
                          />
                          {item.sequence_index != null && (
                            <span className="font-mono text-[10px] text-muted w-6 shrink-0">#{item.sequence_index}</span>
                          )}
                          <span className="font-mono font-semibold shrink-0">{item.case_id}</span>
                          <span className="rounded bg-slate-100 dark:bg-slate-800 px-1.5 py-0.5 text-[10px] text-muted shrink-0">
                            {item.module}
                          </span>
                          <span className="truncate text-muted" title={item.blocker_reason || item.title}>
                            {item.title}
                            {item.blocker_reason && !item.manual_only && (
                              <span className="ml-1.5 text-[10px] text-fail">· {item.blocker_reason}</span>
                            )}
                          </span>
                        </div>
                        <Badge
                          className={
                            item.manual_only
                              ? 'bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-200'
                              : item.readiness_status === 'Design Ready / Pending Runtime Validation'
                                ? 'bg-sky-100 text-sky-900 dark:bg-sky-950 dark:text-sky-200'
                                : item.readiness_status === 'Pending Developer ID Implementation'
                                  ? 'bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-200'
                                  : statusBadge(
                                      item.readiness_status === 'Blocked'
                                        ? 'failed'
                                        : item.readiness_status === 'Ready for Execution' ||
                                            item.readiness_status === 'Runtime Verified'
                                          ? 'passed'
                                          : 'pending',
                                    )
                          }
                        >
                          {item.manual_only
                            ? 'Manual-only'
                            : item.readiness_status === 'Design Ready / Pending Runtime Validation'
                              ? 'Design Ready'
                              : item.readiness_status === 'Pending Developer ID Implementation'
                                ? 'Pending Dev ID'
                                : item.readiness_status}
                        </Badge>
                      </label>
                    )
                  })
                )}
              </div>
            </div>

            {/* Unified Execution Actions */}
            <div className="flex flex-wrap items-center gap-2 pt-3 border-t border-border/70">
              <Button variant="secondary" onClick={previewExecutionPlan} disabled={ planBusy}>
                <ShieldCheck className="h-4 w-4" />
                {planBusy ? 'Building Plan…' : 'Preview Execution Plan'}
              </Button>
              <Button
                variant="accent"
                onClick={startUnified}
                disabled={Boolean(startDisabledReason)}
                title={startDisabledReason || 'Run automatic preflight and start execution'}
              >
                <Play className="h-4 w-4" />
                {starting
                  ? 'Preparing & Running Preflight…'
                  : selectedDeviceUdids.length > 1
                    ? `Start Execution (${selectedDeviceUdids.length} Devices)`
                    : hasPortalActiveRuns
                      ? 'Start Another Run'
                      : 'Start Execution'}
              </Button>
              {startDisabledReason && !starting && (
                <span className="text-[11px] text-blocked">{startDisabledReason}</span>
              )}
              {runId && !isRunActive && (
                <Button variant="secondary" onClick={retryFailed} disabled={starting}>
                  <RotateCcw className="h-4 w-4" />
                  Retry Failed / Blocked
                </Button>
              )}
              {runId && (
                <Button
                  variant="danger"
                  onClick={cancel}
                  disabled={!isRunActive || cancelling || run?.status === 'cancelling' || Boolean(run?.cancel_requested)}
                >
                  <Square className="h-3.5 w-3.5" />
                  {cancelling || run?.status === 'cancelling' || Boolean(run?.cancel_requested) ? 'Stopping…' : 'Stop Focused Run'}
                </Button>
              )}
              {detail?.execution?.report_excel && (
                <a
                  className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-border bg-surface px-3 text-xs font-semibold text-accent hover:border-accent/60"
                  href={withProject(`/api/execution/${runId}/report/excel`)}
                >
                  <Download className="h-3.5 w-3.5" />
                  Excel Report
                </a>
              )}
              {detail?.execution?.report_html && (
                <a
                  className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-border bg-surface px-3 text-xs font-semibold text-accent hover:border-accent/60"
                  href={withProject(`/api/execution/${runId}/report/html`)}
                  target="_blank"
                  rel="noreferrer"
                >
                  <Download className="h-3.5 w-3.5" />
                  HTML Report
                </a>
              )}
              <ExecutionDownloadActions
                runId={runId || detail?.execution?.run_id}
                batchId={activeBatchId || detail?.execution?.batch_id}
              />
            </div>
          </div>
        </SectionCard>

        {/* Multi-Device Selector */}
        <SectionCard
          className="xl:col-span-4"
          title={`${platform === 'ios' ? 'Connected iOS Devices' : 'Detected Android Devices'} (${devices.length})`}
          subtitle={platform === 'ios'
            ? 'Portal-wide Mac Appium host. Select any connected iPhone — XCUITest/WDA session verification runs automatically on Start Execution (manual Verify is optional).'
            : 'Select one or multiple connected Android devices for simultaneous execution'}
          actions={
            devices.length > 0 && (
              <div className="flex items-center gap-1.5 text-[11px]">
                <button
                  type="button"
                  disabled={false}
                  onClick={selectAllConnectedDevices}
                  className="font-semibold text-accent hover:underline"
                >
                  Select All Connected
                </button>
                {selectedDeviceUdids.length > 0 && (
                  <button
                    type="button"
                    disabled={false}
                    onClick={() => setSelectedDeviceUdids([])}
                    className="text-muted hover:text-navy-950"
                  >
                    Clear
                  </button>
                )}
              </div>
            )
          }
        >
          {devices.length === 0 ? (
            <EmptyState
              icon={<Smartphone className="h-7 w-7" />}
              title={platform === 'ios' ? 'No iOS devices in inventory' : 'No Android devices connected'}
              description={platform === 'ios'
                ? 'Set the portal-wide Mac Appium URL in Settings → Devices & Workers, connect a trusted iPhone to the Mac, then Refresh Devices. Optional SSH user enables UDID inventory.'
                : 'Connect one or more physical Android devices via USB debugging, then click Refresh Devices.'}
            />
          ) : (
            <div className="space-y-2.5">
              {devices.map((d) => {
                const isSelected = selectedDeviceUdids.includes(d.udid)
                return (
                  <button
                    key={d.udid}
                    type="button"
                    disabled={false}
                    onClick={() => toggleDeviceUdid(d.udid)}
                    className={cn(
                      'w-full rounded-xl border p-3.5 text-left transition space-y-1.5',
                      isSelected
                        ? 'border-accent bg-blue-50/50 dark:bg-blue-950/20 ring-1 ring-accent/30'
                        : 'border-border bg-surface hover:border-slate-300 dark:hover:border-slate-700',
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2 min-w-0">
                        <input
                          type="checkbox"
                          readOnly
                          checked={isSelected}
                          aria-label={`Select device ${d.udid}`}
                        />
                        <span className="font-semibold text-sm truncate">{d.name || d.udid}</span>
                      </div>
                      <Badge className={statusBadge(d.status)}>{d.status}</Badge>
                    </div>
                    <div className="text-xs font-mono text-muted">{d.udid}</div>
                    <div className="flex items-center justify-between text-[11px] text-muted pt-1">
                      <span>OS {d.os_version || 'n/a'}</span>
                      <span className={d.app_installed === true ? 'text-pass font-semibold' : 'text-muted'}>
                        App installed:{' '}
                        {d.app_installed === true
                          ? 'Yes'
                          : d.app_installed === false
                            ? 'No'
                            : platform === 'ios'
                              ? 'Unknown until Verify'
                              : 'Unknown'}
                      </span>
                    </div>
                    {d.action_hint && (
                      <div className="text-[11px] text-blocked pt-0.5">{d.action_hint}</div>
                    )}
                  </button>
                )
              })}
            </div>
          )}
        </SectionCard>
      </div>

      {/* Simultaneous Multi-Device Run Switcher */}
      {batchRuns.length > 1 && (
        <SectionCard
          title={`Simultaneous Multi-Device Batch (${batchRuns.length} Devices)`}
          subtitle="Select a device tab to inspect its live logs, case outcomes, and downloadable reports"
        >
          <div className="flex flex-wrap gap-2">
            {batchRuns.map((br) => (
              <Button
                key={br.run_id}
                size="sm"
                variant={br.run_id === runId ? 'accent' : 'secondary'}
                onClick={() => switchToBatchRun(br.run_id)}
              >
                <Smartphone className="h-3.5 w-3.5" />
                {br.device_udid || 'auto'} · {br.run_id}
              </Button>
            ))}
          </div>
        </SectionCard>
      )}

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
                <div
                  key={j.journey_id}
                  className="rounded-xl border border-border bg-slate-50/70 dark:bg-slate-900/40 p-3 space-y-2"
                >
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
                      <div
                        key={`${j.journey_id}-${step.screen_id}-${idx}`}
                        className="flex items-center justify-between gap-2 rounded bg-surface border border-border/70 px-2.5 py-1.5"
                      >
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

      {/* Automatic Preflight Results Panel */}
      {preflightByDevice && (
        <SectionCard
          title="Automatic Preflight Results"
          subtitle="Performed automatically on Start Execution · locator availability is verified during Appium execution"
          actions={
            <Button size="sm" variant="ghost" onClick={() => setPreflightByDevice(null)}>
              <X className="h-4 w-4" />
            </Button>
          }
        >
          <div className="space-y-4">
            {Object.entries(preflightByDevice).map(([devKey, pf]) => {
              const checks: any[] = pf.checks || []
              const checkOk = (c: any) =>
                c.ok === true || c.status === 'pass' || c.status === 'ok' || c.status === 'not_applicable'
              const allPassed = checks.every(checkOk)
              const effectiveOk = Boolean(pf.ok) && allPassed
              return (
              <div key={devKey} className="space-y-2">
                <div className="flex items-center gap-2 text-xs font-semibold">
                  <Smartphone className="h-3.5 w-3.5 text-muted" />
                  <span>Target: {devKey}</span>
                  <Badge className={statusBadge(effectiveOk ? 'passed' : 'failed')}>
                    {effectiveOk ? 'All Checks Passed' : 'Attention Required'}
                  </Badge>
                </div>
                <div className="grid md:grid-cols-2 lg:grid-cols-3 gap-2.5">
                  {checks.map((c: any) => (
                    <div
                      key={`${devKey}-${c.name}`}
                      className={cn(
                        'rounded-lg border p-3 text-xs space-y-1',
                        checkOk(c)
                          ? 'border-emerald-200 bg-emerald-50/40 dark:border-emerald-900/50 dark:bg-emerald-950/20'
                          : 'border-red-200 bg-red-50/40 dark:border-red-900/50 dark:bg-red-950/20',
                      )}
                    >
                      <div className="font-semibold flex items-center gap-1.5">
                        {checkOk(c) ? (
                          <CheckCircle2 className="h-3.5 w-3.5 text-pass shrink-0" />
                        ) : (
                          <XCircle className="h-3.5 w-3.5 text-fail shrink-0" />
                        )}
                        <span>{c.name}</span>
                      </div>
                      <div className="text-muted">{c.detail}</div>
                      {!checkOk(c) && c.remediation && (
                        <div className="text-blocked font-medium pt-0.5">{c.remediation}</div>
                      )}
                    </div>
                  ))}
                </div>
              </div>
              )
            })}
          </div>
        </SectionCard>
      )}

      <MultiDeviceExecutionPanel
        batchId={activeBatchId || detail?.execution?.batch_id || null}
        runId={runId || detail?.execution?.run_id || null}
        activeRuns={activeRuns}
        onFocusRun={(id) => switchToBatchRun(id)}
        onOpenCaseArtifacts={(rid, cid) => {
          if (rid !== runId) switchToBatchRun(rid)
          openFailLogs(cid)
        }}
      />

      {/* Live Progress & Case Results */}
      <div className="grid lg:grid-cols-2 gap-4">
        <SectionCard
          title="Live Execution Console"
          subtitle={
            detail?.execution
              ? (() => {
                  const res: any[] = detail.results || []
                  const passed = res.length ? res.filter((r) => r.status === 'passed').length : (detail.execution.passed ?? 0)
                  const failed = res.length ? res.filter((r) => r.status === 'failed').length : (detail.execution.failed ?? 0)
                  const skipped = res.length ? res.filter((r) => r.status === 'skipped').length : (detail.execution.skipped ?? 0)
                  const blocked = res.length ? res.filter((r) => r.status === 'blocked').length : (detail.execution.blocked ?? 0)
                  const errored = res.length
                    ? res.filter((r) => r.status === 'error' || r.status === 'error_infra').length
                    : (detail.execution.error_infra ?? 0)
                  const notExecuted = res.length
                    ? res.filter((r) => r.status === 'not_executed').length
                    : 0
                  const aborted = res.length
                    ? res.filter((r) => r.status === 'aborted' || r.status === 'cancelled').length
                    : 0
                  const pending = res.length
                    ? res.filter((r) => r.status === 'pending' || r.status === 'queued' || r.status === 'running').length
                    : Math.max(0, (detail.execution.total ?? 0) - passed - failed - skipped - blocked - errored - notExecuted)
                  const validProductTotal = passed + failed
                  const productRateText =
                    validProductTotal > 0 ? `Product Pass Rate ${Math.round((passed / validProductTotal) * 100)}%` : 'Product Pass Rate n/a'
                  const parts = [
                    `Run ${detail.execution.run_id}`,
                    `Passed ${passed}`,
                    `Test Failed ${failed}`,
                    `Infra Error ${errored}`,
                    `Blocked ${blocked}`,
                    `Skipped ${skipped}`,
                  ]
                  if (notExecuted) parts.push(`Not Executed ${notExecuted}`)
                  if (aborted) parts.push(`Aborted ${aborted}`)
                  if (pending) parts.push(`Pending ${pending}`)
                  parts.push(productRateText)
                  return parts.join(' · ')
                })()
              : 'Logs stream in real time once execution starts'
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
          subtitle="Ordered by approved Figma/DFD sequence · click Fail logs for screenshots and stack traces"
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
                      <Badge className={statusBadge(r.status)}>
                        {r.status === 'error' || r.status === 'error_infra'
                          ? 'infra error'
                          : r.status === 'not_executed'
                            ? 'not executed'
                            : r.status}
                      </Badge>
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
                      <a
                        className="text-xs font-semibold text-accent underline"
                        href={href}
                        target="_blank"
                        rel="noreferrer"
                      >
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
