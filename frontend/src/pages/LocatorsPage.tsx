import { useEffect, useMemo, useRef, useState } from 'react'
import { ClearModuleDataButton } from '@/components/ClearModuleDataButton'
import { AiActionButton } from '@/components/AiActionButton'
import { AutomationIdReviewPanel } from '@/components/AutomationIdReviewPanel'
import { useNavigate } from 'react-router-dom'
import {
  AlertTriangle,
  CheckCircle2,
  Crosshair,
  Download,
  FileJson,
  GitCompare,
  HelpCircle,
  History,
  Plus,
  RefreshCw,
  Search,
  ShieldAlert,
  Smartphone,
  Sparkles,
  X,
} from 'lucide-react'
import { api, withProject, type LocatorCoverage } from '@/lib/api'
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
import { statusBadge } from '@/lib/utils'
import { useProject } from '@/lib/project'

const STATUS_LABELS: Record<string, string> = {
  figma_extracted: 'Design Ready (Figma)',
  developer_provided: 'Design Ready (Dev Doc)',
  verified: 'Runtime Verified',
  unverified: 'Design Ready',
  missing: 'Missing',
  duplicate: 'Duplicate',
  stale: 'Stale',
  superseded: 'Superseded (History)',
  imported: 'Design Ready (Imported)',
  discovered: 'Discovered (Mapped)',
  invalid: 'Confirmed Invalid',
}
const MANUAL_STATUSES = ['figma_extracted', 'unverified', 'missing', 'duplicate', 'stale', 'imported', 'invalid']
const statusLabel = (s: string) => STATUS_LABELS[s] || s

export function LocatorsPage() {
  const { project } = useProject()
  const navigate = useNavigate()
  const [items, setItems] = useState<any[]>([])
  const [total, setTotal] = useState(0)
  const [coverage, setCoverage] = useState<LocatorCoverage | null>(null)
  const [platform, setPlatform] = useState('android')
  const [q, setQ] = useState('')
  const [status, setStatus] = useState('')
  const [screenFilter, setScreenFilter] = useState('')
  const [page, setPage] = useState(1)
  const pageSize = 50
  const [serverScreenOptions, setServerScreenOptions] = useState<{ id: string; label: string }[] | null>(null)
  const [hasUnlinkedScreens, setHasUnlinkedScreens] = useState(false)
  const prevProjectIdRef = useRef<number | undefined>(undefined)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [hierarchy, setHierarchy] = useState<any>(null)
  const [editing, setEditing] = useState<any | null>(null)
  const [showAddForm, setShowAddForm] = useState(false)
  const [showImportForm, setShowImportForm] = useState(false)
  const [importText, setImportText] = useState('')
  const [form, setForm] = useState({
    case_id: '',
    element_key: '',
    strategy: 'ACCESSIBILITY_ID',
    value: '',
    platform: 'android',
  })
  const [appPackage, setAppPackage] = useState(project?.app_package || 'com.caglobal.hp.sprocket')
  const [tierSummary, setTierSummary] = useState<any | null>(null)
  const [missingReport, setMissingReport] = useState<any | null>(null)
  const [conflictsReport, setConflictsReport] = useState<any | null>(null)
  const [differencesReport, setDifferencesReport] = useState<any | null>(null)
  const [figmaSyncReport, setFigmaSyncReport] = useState<any | null>(null)
  const [evidenceItems, setEvidenceItems] = useState<any[] | null>(null)
  const [selectedLocatorDetail, setSelectedLocatorDetail] = useState<any | null>(null)
  const [showRuntimeDiag, setShowRuntimeDiag] = useState(false)
  const [showIdReview, setShowIdReview] = useState(false)
  const [runtimeDiscoveryReport, setRuntimeDiscoveryReport] = useState<any | null>(null)
  const [runtimeSearch, setRuntimeSearch] = useState('')
  const [toolBusy, setToolBusy] = useState(false)

  const load = async (opts?: { pageOverride?: number; qOverride?: string; statusOverride?: string; screenOverride?: string }) => {
    if (!project?.id) return
    setError(null)
    const activeQ = opts?.qOverride !== undefined ? opts.qOverride : q
    const activeStatus = opts?.statusOverride !== undefined ? opts.statusOverride : status
    const activeScreen = opts?.screenOverride !== undefined ? opts.screenOverride : screenFilter
    const activePage = opts?.pageOverride ?? page
    const data = await api.locators({
      platform,
      q: activeQ,
      status: activeStatus,
      screen_id: activeScreen || undefined,
      page: activePage,
      page_size: pageSize,
    })
    setItems(data.items)
    setTotal(data.total)
    setCoverage(data.coverage ?? null)
    setTierSummary(data.tier_summary ?? null)
    setServerScreenOptions(data.screen_options ?? null)
    setHasUnlinkedScreens(Boolean(data.has_unlinked_screens))
  }

  useEffect(() => {
    if (!project?.id) return
    if (prevProjectIdRef.current !== undefined && prevProjectIdRef.current !== project.id) {
      prevProjectIdRef.current = project.id
      setQ('')
      setStatus('')
      setScreenFilter('')
      setPage(1)
      setMissingReport(null)
      setConflictsReport(null)
      setDifferencesReport(null)
      setFigmaSyncReport(null)
      setEvidenceItems(null)
      setSelectedLocatorDetail(null)
      load({ pageOverride: 1, qOverride: '', statusOverride: '', screenOverride: '' }).catch((e) =>
        setError(String(e.message || e)),
      )
      return
    }
    prevProjectIdRef.current = project.id
    load().catch((e) => setError(String(e.message || e)))
  }, [project?.id, platform, q, status, screenFilter, page])

  const screenOptions = useMemo(() => {
    if (serverScreenOptions && serverScreenOptions.length > 0) {
      return serverScreenOptions.map((s) => [String(s.id), s.label] as [string, string])
    }
    const map = new Map<string, string>()
    for (const row of items) {
      if (row.screen_id != null) {
        map.set(String(row.screen_id), row.screen_name || `Screen #${row.screen_id}`)
      }
    }
    return [...map.entries()].sort((a, b) => Number(a[0]) - Number(b[0]))
  }, [serverScreenOptions, items])

  const runSyncFromFigma = async () => {
    setToolBusy(true)
    setMessage(null)
    setError(null)
    try {
      const res = await api.syncFigmaLocators(platform)
      setFigmaSyncReport(res)
      setMessage(res.message)
      await load()
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setToolBusy(false)
    }
  }

  const runViewDifferences = async () => {
    setToolBusy(true)
    setMessage(null)
    setError(null)
    try {
      const res = await api.locatorDifferences(platform)
      setDifferencesReport(res)
      setMessage(`Figma vs App differences audit: ${res.total_differences} discrepancy item(s) found.`)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setToolBusy(false)
    }
  }

  const runAskQa = async () => {
    setToolBusy(true)
    try {
      await api.syncClarifications()
      navigate('/clarifications')
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setToolBusy(false)
    }
  }

  const filteredItems = items
  const hasActiveFilters = Boolean(q.trim() || status || screenFilter)
  const totalPages = Math.max(1, Math.ceil(total / pageSize))
  const rangeStart = total === 0 ? 0 : (page - 1) * pageSize + 1
  const rangeEnd = total === 0 ? 0 : Math.min(page * pageSize, total)
  const clearAllFilters = () => {
    setQ('')
    setStatus('')
    setScreenFilter('')
    setPage(1)
  }

  const capture = async () => {
    setMessage(null)
    setError(null)
    setToolBusy(true)
    try {
      const probe = (await api.captureHierarchy({
        platform,
        app_package: appPackage,
        authorize_device: false,
      })) as any
      if (probe?.authorization_required) {
        const ok = window.confirm(
          `${probe.message}\n\nDevice: ${probe.device_label || probe.udid}\nPackage: ${appPackage || 'default'}\n\nProceed to open live Appium session?`,
        )
        if (!ok) {
          setMessage(`Capture Hierarchy cancelled — ${probe.device_label || probe.udid} was not touched.`)
          return
        }
        const result = (await api.captureHierarchy({
          platform,
          app_package: appPackage,
          device_udid: probe.udid,
          authorize_device: true,
        })) as any
        setHierarchy(result)
        setMessage(`Captured live hierarchy from ${result.udid}.`)
        return
      }
      setHierarchy(probe)
      setMessage(`Captured hierarchy from ${probe.udid}.`)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setToolBusy(false)
    }
  }

  const verify = async (id: number) => {
    setError(null)
    try {
      const result = (await api.verifyLocator({ locator_id: id, platform, app_package: appPackage })) as any
      setMessage(`Locator #${id}: ${result.status}`)
      await load()
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    }
  }

  const create = async () => {
    setError(null)
    try {
      await api.createLocator({ ...form, platform })
      setMessage('Locator saved to repository.')
      setForm({ case_id: '', element_key: '', strategy: 'ACCESSIBILITY_ID', value: '', platform })
      setShowAddForm(false)
      await load()
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    }
  }

  const startEdit = (row: any) =>
    setEditing({
      id: row.id,
      strategy: row.strategy,
      value: row.value,
      verification_status: row.verification_status,
      screen_id: row.screen_id ?? '',
    })

  const saveEdit = async () => {
    if (!editing) return
    setError(null)
    try {
      const body: any = {
        strategy: editing.strategy,
        value: editing.value,
        screen_id: editing.screen_id === '' ? null : Number(editing.screen_id),
      }
      if (editing.verification_status !== 'verified') body.verification_status = editing.verification_status
      await api.updateLocator(editing.id, body)
      setMessage(`Locator #${editing.id} updated.`)
      setEditing(null)
      await load()
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    }
  }

  const runImport = async () => {
    setError(null)
    try {
      const parsed = JSON.parse(importText)
      const rows = Array.isArray(parsed) ? parsed : [parsed]
      const result = await api.importLocators(rows.map((r: any) => ({ platform, ...r })))
      setMessage(
        `Import complete: ${result.inserted} inserted · ${result.skipped_existing.length} existing skipped` +
          (result.errors.length ? ` · errors: ${result.errors.join('; ')}` : ''),
      )
      setImportText('')
      setShowImportForm(false)
      await load()
    } catch (e: unknown) {
      setError(`Import failed: ${String((e as Error).message || e)}`)
    }
  }

  const runDiscoverMissing = async () => {
    setToolBusy(true)
    setMessage(null)
    setError(null)
    try {
      const [res, rt] = await Promise.all([
        api.missingLocators(platform),
        api.runtimeDiscoveryTargets(platform),
      ])
      setMissingReport(res)
      setRuntimeDiscoveryReport({ ...rt, status: 'preview' })
      setMessage(
        `Figma mapping scan: ${res.missing_element_count} unmapped element(s), ${res.missing_case_key_count} case key(s) · ` +
        `Runtime discovery targets: ${rt.target_count ?? 0} missing/unverified, ` +
        `${rt.unverified_figma_count ?? 0} unverified Figma ID(s), ` +
        `${rt.non_interactive_skipped_count ?? 0} non-interactive skipped.`,
      )
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setToolBusy(false)
    }
  }

  const runCheckConflicts = async () => {
    setToolBusy(true)
    setMessage(null)
    setError(null)
    try {
      const res = await api.locatorConflicts(platform)
      setConflictsReport(res)
      setMessage(`Conflict scan: ${res.conflict_count} conflict(s) detected.`)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setToolBusy(false)
    }
  }

  const resolveConflictGroup = async (group: any) => {
    const locs = group.locators || []
    if (locs.length < 1) return
    const keeper =
      locs.find((l: any) => l.tier === 'runtime_verified') ||
      locs.find((l: any) => l.tier === 'mapped') ||
      locs[0]
    const deprecateIds = locs.filter((l: any) => l.id !== keeper.id).map((l: any) => l.id)
    setToolBusy(true)
    setError(null)
    try {
      const res = await api.resolveLocatorConflict({
        keep_locator_id: keeper.id,
        deprecate_locator_ids: deprecateIds,
        notes: 'Resolved from portal UI',
      })
      setMessage(res.message)
      await load()
      await runCheckConflicts()
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setToolBusy(false)
    }
  }

  const runBulkVerifyReadiness = async (mode: 'verify_all' | 'verify_screen' | 'retry_failed' = 'verify_all') => {
    setToolBusy(true)
    setMessage(null)
    setError(null)
    try {
      const res = await api.bulkVerifyLocators(
        { platform, dry_run: true, authorize_device: false },
        { mode },
      )
      setMessage(res.message)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setToolBusy(false)
    }
  }

  const runAutoResolveLocatorIssues = async () => {
    setToolBusy(true)
    setMessage(null)
    setError(null)
    try {
      const res = await api.autoResolveLocatorClarifications(platform)
      setMessage(res.message)
      await load()
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setToolBusy(false)
    }
  }

  const runRuntimeAutoDiscovery = async () => {
    setToolBusy(true)
    setMessage(null)
    setError(null)
    try {
      const targetsData = await api.runtimeDiscoveryTargets(platform)
      setRuntimeDiscoveryReport({ ...targetsData, status: 'preview' })
      setMessage(
        `Runtime discovery scan: ${targetsData.target_count ?? 0} missing/unverified target(s), ` +
        `${targetsData.unverified_figma_count ?? 0} unverified Figma ID(s), ` +
        `${targetsData.non_interactive_skipped_count ?? 0} non-interactive validation/system trigger(s) skipped, ` +
        `${targetsData.cached_verified_count ?? 0} cached verified.`,
      )
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setToolBusy(false)
    }
  }

  const runRuntimeDiscoveryOnDevice = async () => {
    setToolBusy(true)
    setMessage(null)
    setError(null)
    try {
      const data = await api.runRuntimeDiscovery({
        platform,
        app_package: appPackage || undefined,
        authorize_device: true,
        refresh_scripts: true,
      })
      setRuntimeDiscoveryReport(data)
      if (!data.ok) {
        setError(data.message || 'Runtime discovery could not complete.')
      } else {
        setMessage(
          `Runtime discovery complete (app v${data.app_version || 'unknown'}): ` +
          `${data.discovered_count ?? 0} verified alternative(s) stored, ` +
          `${data.unresolved_count ?? 0} unresolved, ${data.refreshed_scripts_count ?? 0} script(s) refreshed.`,
        )
        await load()
      }
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setToolBusy(false)
    }
  }

  const openEvidence = async (locatorId?: number) => {
    setToolBusy(true)
    setError(null)
    try {
      const res = await api.locatorEvidence(locatorId)
      setEvidenceItems(res.items || [])
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setToolBusy(false)
    }
  }

  const tiers = tierSummary?.tiers || {}

  return (
    <div className="space-y-6">
      <PageHeader
        title="Locator Repository"
        subtitle={
          <>
            Design-time Figma automation ID source of truth for{' '}
            <span className="font-semibold text-navy-950 dark:text-white">{project?.name}</span> ·{' '}
            <strong>Figma defines. Portal maps &amp; generates. Appium validates during execution.</strong>
          </>
        }
        actions={
          <>
            <ClearModuleDataButton module="locators" />
            <Button size="sm" variant="accent" disabled={toolBusy} onClick={runSyncFromFigma}>
              <RefreshCw className="h-3.5 w-3.5" />
              Fetch / Refresh Figma Locators
            </Button>
            <Button size="sm" variant="secondary" disabled={toolBusy} onClick={runDiscoverMissing}>
              <Sparkles className="h-3.5 w-3.5" />
              View Missing
            </Button>
            <Button size="sm" variant="secondary" disabled={toolBusy} onClick={runCheckConflicts}>
              <ShieldAlert className="h-3.5 w-3.5" />
              Check Duplicates
            </Button>
            <Button size="sm" variant="secondary" disabled={toolBusy} onClick={runRuntimeAutoDiscovery}>
              <Smartphone className="h-3.5 w-3.5" />
              Runtime Discovery
            </Button>
            <Button
              size="sm"
              variant={showIdReview ? 'accent' : 'secondary'}
              onClick={() => setShowIdReview((v) => !v)}
            >
              <CheckCircle2 className="h-3.5 w-3.5" />
              {showIdReview ? 'Hide ID Review' : 'Automation ID Review'}
            </Button>
            <Button size="sm" variant="secondary" disabled={toolBusy} onClick={runAskQa}>
              <HelpCircle className="h-3.5 w-3.5" />
              Ask QA
            </Button>
          </>
        }
      />

      {error && <AlertBanner tone="error" message={error} />}
      {message && <AlertBanner tone="info" message={message} />}

      {showIdReview && (
        <AutomationIdReviewPanel
          platform={platform}
          projectId={project?.id}
          onChanged={() => {
            load().catch(() => {})
          }}
        />
      )}

      {runtimeDiscoveryReport && (
        <SectionCard
          title="Automatic Runtime Locator Discovery"
          subtitle="Figma Automation IDs are preserved as primary; runtime selectors are stored separately as verified alternatives"
          actions={
            <div className="flex items-center gap-2">
              <Button size="sm" variant="accent" disabled={toolBusy} onClick={runRuntimeDiscoveryOnDevice}>
                <Smartphone className="h-3.5 w-3.5" />
                Run Non-Destructive Device Scan
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setRuntimeDiscoveryReport(null)}>
                <X className="h-4 w-4" />
              </Button>
            </div>
          }
        >
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 text-xs">
            <div className="rounded border border-border p-2.5">
              <div className="text-muted">Missing / Unverified</div>
              <div className="text-lg font-semibold">{runtimeDiscoveryReport.target_count ?? 0}</div>
            </div>
            <div className="rounded border border-border p-2.5">
              <div className="text-muted">Non-Interactive Skipped</div>
              <div className="text-lg font-semibold">{runtimeDiscoveryReport.non_interactive_skipped_count ?? 0}</div>
            </div>
            <div className="rounded border border-border p-2.5">
              <div className="text-muted">Cached Verified</div>
              <div className="text-lg font-semibold">{runtimeDiscoveryReport.cached_verified_count ?? 0}</div>
            </div>
            <div className="rounded border border-border p-2.5">
              <div className="text-muted">Discovered / Verified</div>
              <div className="text-lg font-semibold text-pass">{runtimeDiscoveryReport.discovered_count ?? 0}</div>
            </div>
          </div>
          {(runtimeDiscoveryReport.discovered?.length ?? 0) > 0 && (
            <div className="mt-3 text-xs space-y-1">
              <div className="font-semibold">Discovered &amp; Verified Alternatives</div>
              {runtimeDiscoveryReport.discovered.slice(0, 10).map((d: any) => (
                <div key={`${d.case_id}-${d.label}`} className="flex flex-wrap items-center gap-2 rounded bg-emerald-50/40 dark:bg-emerald-950/20 px-2.5 py-1.5 font-mono">
                  <span className="font-semibold">{d.label}</span>
                  <Badge className={statusBadge('verified')}>{d.strategy}</Badge>
                  <span>{d.value}</span>
                  <span className="text-muted">({d.matched_via}, {Math.round((d.confidence ?? 0) * 100)}%, v{d.app_version})</span>
                </div>
              ))}
            </div>
          )}
          {(runtimeDiscoveryReport.unresolved?.length ?? 0) > 0 && (
            <div className="mt-3 text-xs space-y-1">
              <div className="font-semibold">Unresolved Targets (Need Navigation to Screen or Dev ID)</div>
              {runtimeDiscoveryReport.unresolved.slice(0, 10).map((u: any) => (
                <div key={`${u.case_id}-${u.label}`} className="flex flex-wrap items-center gap-2 rounded bg-amber-50/40 dark:bg-amber-950/20 px-2.5 py-1.5">
                  <span className="font-semibold">{u.case_id}</span>
                  <span>{u.label}</span>
                  <span className="text-muted">— {u.unresolved_reason || u.source_reason}</span>
                </div>
              ))}
            </div>
          )}
          {(() => {
            const inventory: any[] = runtimeDiscoveryReport.targets || runtimeDiscoveryReport.unresolved || []
            const needle = runtimeSearch.trim().toLowerCase()
            const filtered = needle
              ? inventory.filter((row) =>
                  `${row.case_id} ${row.screen_name || ''} ${row.label || ''} ${row.expected_figma_id || ''} ${row.unresolved_reason || row.source_reason || ''}`
                    .toLowerCase()
                    .includes(needle),
                )
              : inventory
            if (inventory.length === 0) return null
            return (
              <div className="mt-4 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="text-xs font-semibold">
                    Missing / Unverified Locator Inventory ({filtered.length} of {inventory.length})
                  </div>
                  <Input
                    className="h-8 w-64 text-xs"
                    placeholder="Filter by case, screen, element, reason..."
                    value={runtimeSearch}
                    onChange={(e) => setRuntimeSearch(e.target.value)}
                  />
                </div>
                <div className="overflow-x-auto rounded border border-border max-h-80">
                  <table className="w-full text-[11px]">
                    <thead className="bg-slate-50/80 dark:bg-slate-900/50 border-b border-border sticky top-0">
                      <tr className="text-left text-muted">
                        <th className="p-2">Case ID</th>
                        <th className="p-2">Screen</th>
                        <th className="p-2">Element / Control</th>
                        <th className="p-2">Expected Figma ID</th>
                        <th className="p-2">Platform</th>
                        <th className="p-2">Interactivity</th>
                        <th className="p-2">Locator Status</th>
                        <th className="p-2">Discovery Status</th>
                        <th className="p-2">Runtime Alt</th>
                        <th className="p-2">Unresolved Reason</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border/60">
                      {filtered.map((row, idx) => (
                        <tr key={`${row.case_id}-${row.screen_id}-${row.label}-${idx}`}>
                          <td className="p-2 font-mono font-semibold whitespace-nowrap">{row.case_id}</td>
                          <td className="p-2">{row.screen_name || `#${row.screen_id ?? '—'}`}</td>
                          <td className="p-2 font-medium">{row.label}</td>
                          <td className="p-2 font-mono text-muted">{row.expected_figma_id || '—'}</td>
                          <td className="p-2 uppercase">{row.platform || platform}</td>
                          <td className="p-2">{row.interactivity || row.target_kind || '—'}</td>
                          <td className="p-2">{row.current_locator_status || 'missing'}</td>
                          <td className="p-2">{row.runtime_discovery_status || 'pending_discovery'}</td>
                          <td className="p-2 font-mono text-pass">{row.existing_runtime_alternative || '—'}</td>
                          <td className="p-2 text-muted">{row.unresolved_reason || row.source_reason || '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )
          })()}
        </SectionCard>
      )}

      {/* Simplified Design-Time Locator Repository KPIs (no runtime verification prerequisite) */}
      <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-3">
        <KpiCard
          label="Total IDs"
          value={coverage?.total ?? total}
          hint={`${platform.toUpperCase()} active Figma/dev IDs`}
          icon={<Crosshair className="h-4 w-4" />}
          onClick={() => setStatus('')}
          active={status === ''}
        />
        <KpiCard
          label="Unique IDs"
          value={(coverage as any)?.unique_locator_ids ?? coverage?.total ?? total}
          hint="Distinct developer automation IDs"
          tone="accent"
          onClick={() => setStatus('figma_extracted')}
          active={status === 'figma_extracted'}
        />
        <KpiCard
          label="Shared IDs"
          value={(coverage as any)?.shared_locator_occurrences ?? 0}
          hint="Cross-screen reused occurrences"
        />
        <KpiCard
          label="Mapped Cases"
          value={coverage ? `${coverage.cases_with_locators}/${coverage.total_cases}` : '—'}
          hint={`+${(coverage as any)?.cases_manual_or_gesture ?? 0} gesture/splash · ${coverage?.cases_without_locators ?? 0} unmapped`}
          tone={coverage && (coverage.cases_without_locators ?? 0) === 0 ? 'pass' : 'default'}
        />
        <KpiCard
          label="Missing Mandatory IDs"
          value={(coverage as any)?.missing_element_count ?? 0}
          hint={`${(coverage as any)?.assertion_targets_without_id_count ?? 0} visual/text · ${(coverage as any)?.missing_case_key_count ?? 0} missing keys`}
          tone={
            ((coverage as any)?.missing_element_count ?? 0) > 0 ||
            ((coverage as any)?.missing_case_key_count ?? 0) > 0
              ? 'blocked'
              : 'pass'
          }
          onClick={runDiscoverMissing}
        />
        <KpiCard
          label="Design Readiness"
          value={
            (coverage as any)?.design_readiness_pct != null
              ? `${(coverage as any).design_readiness_pct}%`
              : (coverage?.total ?? total) > 0
                ? 'Ready'
                : 'Pending'
          }
          hint="Figma IDs trusted · validated on run"
          tone={
            (coverage as any)?.design_readiness_status === 'ready'
              ? 'pass'
              : (coverage as any)?.design_readiness_status === 'partial'
                ? 'accent'
                : 'default'
          }
        />
      </div>

      {/* Optional Runtime Diagnostics Section (collapsible; never required for design-time or execution preflight) */}
      <SectionCard
        title="Optional Runtime Diagnostics"
        subtitle="Diagnostics only — not required for mapping, script generation, or execution preflight. Actual locator availability is validated automatically during Appium execution."
        actions={
          <Button size="sm" variant="secondary" onClick={() => setShowRuntimeDiag((v) => !v)}>
            <Smartphone className="h-3.5 w-3.5" />
            {showRuntimeDiag ? 'Hide Diagnostics' : 'Show Optional Diagnostics'}
          </Button>
        }
        bodyClassName={showRuntimeDiag ? 'p-4 space-y-4' : 'hidden'}
      >
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <KpiCard
            label="Pre-Verified (Optional)"
            value={tiers.runtime_verified ?? coverage?.verified ?? 0}
            hint="Cached device diagnostic checks"
            tone={(tiers.runtime_verified ?? coverage?.verified ?? 0) > 0 ? 'pass' : 'default'}
            onClick={() => setStatus(status === 'verified' ? '' : 'verified')}
            active={status === 'verified'}
          />
          <KpiCard
            label="Confirmed Runtime Mismatches"
            value={coverage?.invalid ?? 0}
            hint="Unverified IDs are never marked invalid"
            tone={(coverage?.invalid ?? 0) > 0 ? 'blocked' : 'default'}
            onClick={() => setStatus(status === 'invalid' ? '' : 'invalid')}
            active={status === 'invalid'}
          />
          <KpiCard
            label="Diagnostic Evidence Rows"
            value={tierSummary?.evidence_count ?? 0}
            hint="Preserved historical runtime checks"
            onClick={() => openEvidence()}
          />
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="secondary" disabled={toolBusy} onClick={() => runBulkVerifyReadiness('verify_all')}>
            <CheckCircle2 className="h-3.5 w-3.5" />
            Optional Verify All
          </Button>
          <Button size="sm" variant="secondary" disabled={toolBusy} onClick={() => runBulkVerifyReadiness('retry_failed')}>
            <RefreshCw className="h-3.5 w-3.5" />
            Retry Failed
          </Button>
          <Button size="sm" variant="secondary" disabled={toolBusy} onClick={runAutoResolveLocatorIssues}>
            <Sparkles className="h-3.5 w-3.5" />
            Auto Resolve Technical Failures
          </Button>
          <Button size="sm" variant="secondary" disabled={toolBusy} onClick={runViewDifferences}>
            <GitCompare className="h-3.5 w-3.5" />
            Figma vs App Differences
          </Button>
          <Button size="sm" variant="secondary" disabled={toolBusy} onClick={() => openEvidence()}>
            <History className="h-3.5 w-3.5" />
            Evidence ({tierSummary?.evidence_count ?? 0})
          </Button>
          <Button size="sm" variant="secondary" disabled={toolBusy} onClick={capture}>
            <Smartphone className="h-3.5 w-3.5" />
            Capture Hierarchy
          </Button>
        </div>
      </SectionCard>

      {/* Diagnostic Panels (Figma Sync Diff, Figma vs App Differences, Missing, Conflicts, Evidence) */}
      {figmaSyncReport && (
        <SectionCard
          title="Figma Locator Synchronization Summary"
          subtitle={`File ${figmaSyncReport.figma_file_key || 'n/a'} · Version #${figmaSyncReport.figma_version_id || '—'} · Exact Figma values preserved`}
          actions={
            <Button size="sm" variant="ghost" onClick={() => setFigmaSyncReport(null)}>
              <X className="h-4 w-4" />
            </Button>
          }
        >
          <div className="grid grid-cols-2 sm:grid-cols-6 gap-2 text-xs">
            {[
              { k: 'Added', v: figmaSyncReport.added_count },
              { k: 'Modified', v: figmaSyncReport.modified_count },
              { k: 'Removed', v: figmaSyncReport.removed_count },
              { k: 'Marked Stale', v: figmaSyncReport.marked_stale_count },
              { k: 'Same-Screen Dups', v: figmaSyncReport.same_screen_duplicate_count },
              { k: 'Impacted Cases', v: (figmaSyncReport.impacted_case_ids || []).length },
            ].map((s) => (
              <div key={s.k} className="rounded-lg border border-border bg-slate-50/70 dark:bg-slate-900/40 px-3 py-2">
                <div className="text-[10px] uppercase text-muted">{s.k}</div>
                <div className="font-display text-base font-bold tabular-nums mt-0.5">{s.v ?? 0}</div>
              </div>
            ))}
          </div>
        </SectionCard>
      )}

      {differencesReport && (
        <SectionCard
          title={`Figma vs Application Differences (${differencesReport.total_differences})`}
          subtitle="Runtime verification mismatches, stale Figma changes, duplicates, or non-Figma provenance entries"
          actions={
            <div className="flex items-center gap-2">
              <Button size="sm" variant="secondary" onClick={runAskQa}>
                Ask QA
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setDifferencesReport(null)}>
                <X className="h-4 w-4" />
              </Button>
            </div>
          }
        >
          {(differencesReport.items || []).length === 0 ? (
            <div className="text-xs text-pass font-medium">
              No Figma vs application discrepancies or provenance violations recorded.
            </div>
          ) : (
            <div className="divide-y divide-border/70 text-xs max-h-64 overflow-y-auto">
              {(differencesReport.items || []).map((d: any) => (
                <div key={`${d.locator_id}-${d.issue_type}`} className="py-2 flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <span className="font-semibold">{d.screen_name || `Screen #${d.screen_id}`}</span>
                    {d.figma_element_node_id && (
                      <span className="ml-1.5 font-mono text-[11px] text-muted">[{d.figma_element_node_id}]</span>
                    )}
                    {' · '}
                    <code className="rounded bg-slate-100 dark:bg-slate-900 px-1.5 py-0.5">{d.value}</code>
                    <div className="text-muted mt-0.5">{d.detail}</div>
                  </div>
                  <Badge className={statusBadge('failed')}>{d.issue_type}</Badge>
                </div>
              ))}
            </div>
          )}
        </SectionCard>
      )}

      {missingReport && (
        <SectionCard
          title={`Missing Locators (${missingReport.missing_element_count} elements · ${missingReport.missing_case_key_count} case keys)`}
          subtitle="Interactive Figma elements or test case keys without an active locator"
          actions={
            <Button size="sm" variant="ghost" onClick={() => setMissingReport(null)}>
              <X className="h-4 w-4" />
            </Button>
          }
        >
          {(missingReport.missing_elements || []).length === 0 ? (
            <div className="text-xs text-muted">No missing interactive elements found.</div>
          ) : (
            <div className="divide-y divide-border/70 text-xs max-h-60 overflow-y-auto">
              {(missingReport.missing_elements || []).slice(0, 20).map((m: any) => (
                <div key={m.element_id} className="py-2 flex items-center justify-between gap-3">
                  <div>
                    <span className="font-semibold">{m.screen_name || `Screen #${m.screen_id}`}</span> ·{' '}
                    <code className="rounded bg-slate-100 dark:bg-slate-900 px-1.5 py-0.5">{m.element_key}</code>{' '}
                    <span className="text-muted">({m.element_name || m.element_type})</span>
                  </div>
                  <span className="text-blocked shrink-0">{m.reason}</span>
                </div>
              ))}
            </div>
          )}
        </SectionCard>
      )}

      {conflictsReport && (
        <SectionCard
          title={`Locator Conflicts (${conflictsReport.conflict_count})`}
          subtitle="Duplicate or contradictory locator mappings for the same element or case key"
          actions={
            <Button size="sm" variant="ghost" onClick={() => setConflictsReport(null)}>
              <X className="h-4 w-4" />
            </Button>
          }
        >
          {(conflictsReport.conflicts || []).length === 0 ? (
            <div className="text-xs text-pass font-medium">No locator conflicts detected.</div>
          ) : (
            <div className="divide-y divide-border/70 text-xs">
              {(conflictsReport.conflicts || []).map((c: any) => (
                <div key={c.conflict_id} className="py-2.5 flex flex-wrap items-center justify-between gap-3">
                  <div>
                    <div className="font-semibold text-fail flex items-center gap-1.5">
                      <AlertTriangle className="h-3.5 w-3.5" />
                      {c.message}
                    </div>
                    <div className="text-muted mt-0.5 font-mono">
                      {(c.locators || [])
                        .map((l: any) => `#${l.id} [${l.tier}] ${l.strategy}=${l.value}`)
                        .join('  vs  ')}
                    </div>
                  </div>
                  <Button size="sm" variant="secondary" disabled={toolBusy} onClick={() => resolveConflictGroup(c)}>
                    Resolve Conflict
                  </Button>
                </div>
              ))}
            </div>
          )}
        </SectionCard>
      )}

      {evidenceItems && (
        <SectionCard
          title={`Verification & Audit Evidence (${evidenceItems.length})`}
          subtitle="Immutable SQLite records of runtime device verification and conflict resolution"
          actions={
            <Button size="sm" variant="ghost" onClick={() => setEvidenceItems(null)}>
              <X className="h-4 w-4" />
            </Button>
          }
        >
          {evidenceItems.length === 0 ? (
            <div className="text-xs text-muted">No verification or conflict-resolution evidence recorded yet.</div>
          ) : (
            <div className="divide-y divide-border/70 text-xs max-h-60 overflow-y-auto">
              {evidenceItems.slice(0, 20).map((ev: any) => (
                <div key={ev.id} className="py-2 flex items-center justify-between gap-3">
                  <div>
                    Locator <span className="font-mono font-semibold">#{ev.locator_id}</span> ·{' '}
                    <strong>{ev.kind}</strong> → <Badge className={statusBadge(ev.result)}>{ev.result}</Badge>
                  </div>
                  <span className="text-muted truncate max-w-md">{ev.detail || ev.device_udid || '—'}</span>
                </div>
              ))}
            </div>
          )}
        </SectionCard>
      )}

      {/* Filter & Actions Toolbar */}
      <SectionCard bodyClassName="p-4 space-y-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="relative flex-1 min-w-[220px] max-w-sm">
            <Search className="h-4 w-4 text-muted absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
            <Input
              className="pl-9"
              placeholder="Search case, element key, value…"
              value={q}
              onChange={(e) => {
                setQ(e.target.value)
                setPage(1)
              }}
            />
          </div>
          <select
            className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
            value={platform}
            onChange={(e) => {
              setPlatform(e.target.value)
              setPage(1)
            }}
          >
            <option value="android">Android</option>
            <option value="ios">iOS</option>
          </select>
          <select
            className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
            value={status}
            onChange={(e) => {
              setStatus(e.target.value)
              setPage(1)
            }}
          >
            <option value="">All statuses</option>
            {['figma_extracted', 'verified', 'unverified', 'missing', 'duplicate', 'stale', 'imported', 'discovered', 'invalid'].map(
              (s) => (
                <option key={s} value={s}>
                  {statusLabel(s)}
                </option>
              ),
            )}
          </select>
          <select
            className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
            value={screenFilter}
            onChange={(e) => {
              setScreenFilter(e.target.value)
              setPage(1)
            }}
          >
            <option value="">View Screen-wise ({screenOptions.length} screens)</option>
            {(hasUnlinkedScreens || screenFilter === 'unlinked') && <option value="unlinked">Unlinked screen</option>}
            {screenOptions.map(([sid, sname]) => (
              <option key={sid} value={sid}>
                {sname} (#{sid})
              </option>
            ))}
          </select>
          {hasActiveFilters && (
            <Button size="sm" variant="ghost" onClick={clearAllFilters}>
              Clear All Filters
            </Button>
          )}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-border/60">
          <div className="flex items-center gap-2 text-xs text-muted">
            <span className="font-medium">App Package / Bundle:</span>
            <Input
              className="w-56 h-8 text-xs font-mono"
              value={appPackage}
              onChange={(e) => setAppPackage(e.target.value)}
              placeholder="App package / bundle"
              title="App package or iOS bundle ID for device capture/verify"
            />
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" variant="secondary" onClick={() => setShowAddForm((v) => !v)}>
              <Plus className="h-3.5 w-3.5" />
              Map Locator
            </Button>
            <Button size="sm" variant="secondary" onClick={() => setShowImportForm((v) => !v)}>
              <FileJson className="h-3.5 w-3.5" />
              Import JSON
            </Button>
            <a
              className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-border bg-surface px-3 text-xs font-medium text-accent hover:border-accent/60 transition"
              href={withProject('/api/reports/locators/download')}
            >
              <Download className="h-3.5 w-3.5" />
              CSV
            </a>
          </div>
        </div>

        {/* Collapsible Map New Locator Form */}
        {showAddForm && (
          <div className="rounded-xl border border-border bg-slate-50/70 dark:bg-slate-900/40 p-3.5 grid md:grid-cols-5 gap-2">
            <Input
              placeholder="Case ID"
              value={form.case_id}
              onChange={(e) => setForm({ ...form, case_id: e.target.value })}
            />
            <Input
              placeholder="Element key"
              value={form.element_key}
              onChange={(e) => setForm({ ...form, element_key: e.target.value })}
            />
            <select
              className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
              value={form.strategy}
              onChange={(e) => setForm({ ...form, strategy: e.target.value })}
            >
              {['ACCESSIBILITY_ID', 'XPATH', 'ID', 'CLASS_NAME', 'ANDROID_UIAUTOMATOR', 'IOS_PREDICATE', 'IOS_CLASS_CHAIN'].map(
                (s) => (
                  <option key={s}>{s}</option>
                ),
              )}
            </select>
            <Input
              placeholder="Locator value"
              value={form.value}
              onChange={(e) => setForm({ ...form, value: e.target.value })}
            />
            <Button onClick={create}>Save Locator</Button>
          </div>
        )}

        {/* Collapsible JSON Import Form */}
        {showImportForm && (
          <div className="rounded-xl border border-border bg-slate-50/70 dark:bg-slate-900/40 p-3.5 space-y-2">
            <div className="text-xs text-muted">
              Additive JSON import · array of{' '}
              <code>{'{case_id, element_key, strategy, value, screen_id?, verification_status?}'}</code> · Runtime
              Verified cannot be imported directly.
            </div>
            <textarea
              className="w-full h-24 font-mono text-xs rounded-lg border border-border bg-surface p-2.5"
              value={importText}
              onChange={(e) => setImportText(e.target.value)}
              placeholder='[{"case_id":"SENSE-UI-0003","element_key":"tid_continue","strategy":"ACCESSIBILITY_ID","value":"tid_continue"}]'
            />
            <div className="flex justify-end gap-2">
              <Button size="sm" variant="ghost" onClick={() => setShowImportForm(false)}>
                Cancel
              </Button>
              <Button size="sm" disabled={!importText.trim()} onClick={runImport}>
                Import Locators
              </Button>
            </div>
          </div>
        )}
      </SectionCard>

      {/* Locator Table */}
      <SectionCard bodyClassName="p-0">
        {filteredItems.length === 0 ? (
          <div className="p-6">
            {hasActiveFilters && (coverage?.total ?? 0) > 0 ? (
              <EmptyState
                icon={<Crosshair className="h-7 w-7" />}
                title="No locators match these filters"
                description={`This project has ${coverage?.total ?? 0} ${platform} locator(s), but none match the active search, status, or screen filter.`}
                action={
                  <Button variant="secondary" onClick={clearAllFilters}>
                    Clear All Filters
                  </Button>
                }
              />
            ) : (
              <EmptyState
                icon={<Crosshair className="h-7 w-7" />}
                title="No locators found"
                description="Adjust your filters, ingest a Figma snapshot to extract TestIDs, or add a mapped locator above."
              />
            )}
          </div>
        ) : (
          <>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="bg-slate-50/80 dark:bg-slate-900/50 border-b border-border">
                <tr className="text-left text-xs uppercase tracking-wide text-muted">
                  <th className="p-3">Figma Screen</th>
                  <th className="py-3 pr-3">Node ID</th>
                  <th className="py-3 pr-3">Exact Figma Locator</th>
                  <th className="py-3 pr-3">Strategy</th>
                  <th className="py-3 pr-3">Provenance</th>
                  <th className="py-3 pr-3">Status</th>
                  <th className="py-3 pr-4 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/70">
                {filteredItems.map((row) =>
                  editing?.id === row.id ? (
                    <tr key={row.id} className="bg-blue-50/50 dark:bg-blue-950/20">
                      <td className="px-3 py-2 text-xs font-semibold">
                        <div>{row.screen_name || row.case_id}</div>
                        <Input
                          className="h-7 w-20 text-[11px] mt-1"
                          placeholder="screen id"
                          value={editing.screen_id}
                          onChange={(e) => setEditing({ ...editing, screen_id: e.target.value })}
                        />
                      </td>
                      <td className="py-2 pr-2 font-mono text-[11px] text-muted whitespace-nowrap">
                        {row.figma_element_node_id || row.figma_screen_node_id || '—'}
                      </td>
                      <td className="py-2 pr-2">
                        <Input
                          className="h-8 text-xs font-mono"
                          value={editing.value}
                          onChange={(e) => setEditing({ ...editing, value: e.target.value })}
                        />
                      </td>
                      <td className="py-2 pr-2">
                        <select
                          className="h-8 rounded border border-border bg-surface px-1.5 text-xs"
                          value={editing.strategy}
                          onChange={(e) => setEditing({ ...editing, strategy: e.target.value })}
                        >
                          {['ACCESSIBILITY_ID', 'XPATH', 'ID', 'CLASS_NAME', 'ANDROID_UIAUTOMATOR', 'IOS_PREDICATE', 'IOS_CLASS_CHAIN'].map(
                            (s) => (
                              <option key={s}>{s}</option>
                            ),
                          )}
                        </select>
                      </td>
                      <td className="py-2 pr-2 text-[11px] text-muted whitespace-nowrap">
                        {row.provenance_status || row.source}
                      </td>
                      <td className="py-2 pr-2">
                        {editing.verification_status === 'verified' ? (
                          <Badge className={statusBadge('verified')}>{statusLabel('verified')}</Badge>
                        ) : (
                          <select
                            className="h-8 rounded border border-border bg-surface px-1.5 text-xs"
                            value={editing.verification_status}
                            onChange={(e) => setEditing({ ...editing, verification_status: e.target.value })}
                          >
                            {[...new Set([editing.verification_status, ...MANUAL_STATUSES])].map((s) => (
                              <option key={s} value={s}>
                                {statusLabel(s)}
                              </option>
                            ))}
                          </select>
                        )}
                      </td>
                      <td className="px-3 py-2 text-right whitespace-nowrap space-x-1">
                        <Button size="sm" onClick={saveEdit}>
                          Save
                        </Button>
                        <Button size="sm" variant="secondary" onClick={() => setEditing(null)}>
                          Cancel
                        </Button>
                      </td>
                    </tr>
                  ) : (
                    <tr key={row.id} className="hover:bg-slate-50/70 dark:hover:bg-slate-900/40 transition">
                      <td className="px-3 py-2.5 text-xs font-semibold max-w-[160px] truncate" title={row.screen_name || row.case_id}>
                        {row.screen_name || (row.screen_id != null ? `Screen #${row.screen_id}` : row.case_id)}
                      </td>
                      <td className="py-2.5 pr-2 font-mono text-[11px] text-muted whitespace-nowrap">
                        {row.figma_element_node_id || row.figma_screen_node_id || '—'}
                      </td>
                      <td className="py-2.5 pr-2 max-w-[200px] truncate font-mono text-xs font-medium" title={row.value}>
                        {row.value}
                      </td>
                      <td className="py-2.5 pr-2 text-xs font-mono text-muted whitespace-nowrap">{row.strategy}</td>
                      <td className="py-2.5 pr-2 text-[11px] text-muted whitespace-nowrap">
                        {row.provenance_status || row.source}
                      </td>
                      <td className="py-2.5 pr-2 whitespace-nowrap">
                        <Badge className={statusBadge(row.verification_status)}>
                          {statusLabel(row.verification_status)}
                        </Badge>
                      </td>
                      <td className="px-3 py-2.5 text-right whitespace-nowrap space-x-1">
                        <Button size="sm" variant="ghost" onClick={() => setSelectedLocatorDetail(row)}>
                          Details
                        </Button>
                        <Button size="sm" variant="secondary" onClick={() => startEdit(row)}>
                          Edit
                        </Button>
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() => verify(row.id)}
                          title="Verify exact Figma locator on connected device (read-only verification)"
                        >
                          Verify
                        </Button>
                      </td>
                    </tr>
                  ),
                )}
              </tbody>
            </table>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border px-4 py-3 text-xs text-muted">
            <span className="tabular-nums">
              Showing {rangeStart}–{rangeEnd} of {total} matching · page {page} of {totalPages}
            </span>
            <div className="flex items-center gap-2">
              <Button size="sm" variant="secondary" disabled={page <= 1} onClick={() => setPage((p) => Math.max(1, p - 1))}>
                Prev
              </Button>
              <Button size="sm" variant="secondary" disabled={page >= totalPages} onClick={() => setPage((p) => p + 1)}>
                Next
              </Button>
            </div>
          </div>
          </>
        )}
      </SectionCard>

      {/* Element & Locator Detail Modal */}
      {selectedLocatorDetail && (
        <div
          className="fixed inset-0 bg-navy-950/50 backdrop-blur-xs z-50 grid place-items-center p-4"
          onClick={() => setSelectedLocatorDetail(null)}
        >
          <div
            className="max-w-xl w-full rounded-2xl bg-surface border border-border p-6 shadow-xl space-y-4"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-2">
              <div>
                <div className="font-display text-base font-bold">
                  Locator #{selectedLocatorDetail.id} · {selectedLocatorDetail.element_key}
                </div>
                <div className="text-xs text-muted">Case {selectedLocatorDetail.case_id}</div>
              </div>
              <Button size="icon" variant="ghost" onClick={() => setSelectedLocatorDetail(null)}>
                <X className="h-4 w-4" />
              </Button>
            </div>
            <div className="grid grid-cols-2 gap-3 text-xs">
              <div className="rounded-lg border border-border p-3">
                <div className="text-muted">Figma Screen</div>
                <div className="font-semibold mt-0.5">
                  {selectedLocatorDetail.screen_name || (selectedLocatorDetail.screen_id ? `Screen #${selectedLocatorDetail.screen_id}` : 'Unmapped')}
                </div>
                <div className="font-mono text-[11px] text-muted mt-0.5">
                  Screen Node: {selectedLocatorDetail.figma_screen_node_id || '—'}
                </div>
              </div>
              <div className="rounded-lg border border-border p-3">
                <div className="text-muted">Figma Element & Provenance</div>
                <div className="font-mono font-semibold mt-0.5">
                  {selectedLocatorDetail.figma_element_node_id || '—'}
                </div>
                <div className="text-[11px] text-muted mt-0.5">
                  {selectedLocatorDetail.provenance_status || selectedLocatorDetail.source}
                  {selectedLocatorDetail.figma_file_key ? ` · ${selectedLocatorDetail.figma_file_key}` : ''}
                </div>
              </div>
              <div className="rounded-lg border border-border p-3">
                <div className="text-muted">Strategy</div>
                <div className="font-mono font-semibold mt-0.5">{selectedLocatorDetail.strategy}</div>
              </div>
              <div className="rounded-lg border border-border p-3">
                <div className="text-muted">Status</div>
                <div className="mt-1">
                  <Badge className={statusBadge(selectedLocatorDetail.verification_status)}>
                    {statusLabel(selectedLocatorDetail.verification_status)}
                  </Badge>
                </div>
              </div>
              <div className="col-span-2 rounded-lg border border-border p-3">
                <div className="text-muted">Exact Figma Locator Value</div>
                <div className="font-mono text-xs mt-1 break-all">{selectedLocatorDetail.value}</div>
              </div>
            </div>
            <div className="flex justify-end gap-2">
              <AiActionButton
                module="locator_mismatch"
                action="analyse_locator_mismatch"
                label="Analyse Locator Mismatch"
                body={{ locator_id: selectedLocatorDetail.id }}
              />
              <Button
                size="sm"
                variant="secondary"
                onClick={() => {
                  const id = selectedLocatorDetail.id
                  setSelectedLocatorDetail(null)
                  openEvidence(id)
                }}
              >
                View Evidence
              </Button>
              <Button size="sm" onClick={() => setSelectedLocatorDetail(null)}>
                Done
              </Button>
            </div>
          </div>
        </div>
      )}

      {hierarchy && (
        <SectionCard
          title="Latest Captured Device Hierarchy"
          subtitle={`${hierarchy.page_source_path} · ${hierarchy.screenshot_path}`}
        >
          <pre className="text-xs overflow-auto max-h-80 bg-slate-950 text-slate-100 p-4 rounded-xl font-mono">
            {hierarchy.page_source_preview}
          </pre>
        </SectionCard>
      )}
    </div>
  )
}
