import { useEffect, useMemo, useRef, useState } from 'react'
import { ClearModuleDataButton } from '@/components/ClearModuleDataButton'
import { AiActionButton } from '@/components/AiActionButton'
import { GenerationProgressBanner } from '@/components/GenerationProgressBanner'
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
import { api, withProject, type TestCase } from '@/lib/api'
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
import { buildExecutionNavState } from '@/lib/workflowContext'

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
  const [allCases, setAllCases] = useState<TestCase[]>([])
  const [loadingCases, setLoadingCases] = useState(false)
  const [caseSearch, setCaseSearch] = useState('')
  const [caseModuleFilter, setCaseModuleFilter] = useState('')
  const [caseApprovalFilter, setCaseApprovalFilter] = useState('')
  const [caseEligibilityFilter, setCaseEligibilityFilter] = useState('')
  const [casePage, setCasePage] = useState(1)
  const CASE_PAGE_SIZE = 25
  const [summary, setSummary] = useState<any | null>(null)
  const [selected, setSelected] = useState<any | null>(null)
  const [checkedIds, setCheckedIds] = useState<Set<number>>(new Set())
  const [content, setContent] = useState('')
  const [editorMode, setEditorMode] = useState<'preview' | 'edit'>('preview')
  const [search, setSearch] = useState('')
  const [readinessFilter, setReadinessFilter] = useState('')
  const [moduleFilter, setModuleFilter] = useState('')
  const [caseIds, setCaseIds] = useState('')
  const [module, setModule] = useState('')
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [scriptsLoadState, setScriptsLoadState] = useState<'loading' | 'ready' | 'error'>('loading')
  const [casesScopeKey, setCasesScopeKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [genProgress, setGenProgress] = useState<{ label: string; detail?: string } | null>(null)
  const [validation, setValidation] = useState<any | null>(null)
  const prevCasesRef = useRef<{ scopeKey: string; ids: Set<string> }>({ scopeKey: '', ids: new Set() })
  const loadGenerationRef = useRef(0)
  const loadAbortRef = useRef<AbortController | null>(null)
  const caseCacheRef = useRef(new Map<string, { fetchedAt: number; items: TestCase[] }>())
  const scriptContentCacheRef = useRef(new Map<string, string>())
  const contentAbortRef = useRef<AbortController | null>(null)

  const clearStaleScriptSelections = (projectId?: number) => {
    try {
      localStorage.removeItem(selectedCasesKey(undefined))
      if (projectId != null) localStorage.removeItem(selectedCasesKey(projectId))
      for (let i = localStorage.length - 1; i >= 0; i -= 1) {
        const k = localStorage.key(i)
        if (k && k.startsWith('map-selected-cases:')) localStorage.removeItem(k)
      }
    } catch {
      /* ignore browser storage errors */
    }
  }

  const fetchAllProjectCases = async (
    plat: 'android' | 'ios',
    targetProjectId: number,
    generation: number,
    signal?: AbortSignal,
    force = false,
  ) => {
    const scopeKey = `${targetProjectId}:${plat}`
    const cached = caseCacheRef.current.get(scopeKey)
    if (!force && cached && Date.now() - cached.fetchedAt < 60_000) {
      setAllCases(cached.items)
      setCasesScopeKey(scopeKey)
      setLoadingCases(false)
      return
    }
    setLoadingCases(true)
    try {
      const collected: TestCase[] = []
      let page = 1
      let total = 0
      do {
        const res = await api.testCases({ platform: plat, page, page_size: 200 }, signal)
        collected.push(...(res.items || []))
        total = res.total || 0
        if (!(res.items || []).length) break
        page += 1
      } while (collected.length < total && page <= 50)
      if (generation !== loadGenerationRef.current) return
      caseCacheRef.current.set(scopeKey, { fetchedAt: Date.now(), items: collected })
      setAllCases(collected)
      setCasesScopeKey(scopeKey)
    } finally {
      if (generation === loadGenerationRef.current) setLoadingCases(false)
    }
  }

  const load = async (plat: 'android' | 'ios', projectId: number, forceCases = false) => {
    loadAbortRef.current?.abort()
    const controller = new AbortController()
    loadAbortRef.current = controller
    const generation = ++loadGenerationRef.current
    setError(null)
    setScriptsLoadState('loading')
    setSummary(null)
    try {
      const [rows, sum] = await Promise.all([
        api.scripts({ platform: plat, signal: controller.signal }),
        // Readiness is computed once with the script list; this summary is aggregate metadata only.
        api.scriptsSummary({ signal: controller.signal }),
        fetchAllProjectCases(plat, projectId, generation, controller.signal, forceCases),
      ])
      if (generation !== loadGenerationRef.current || controller.signal.aborted) return
      setScripts(rows)
      setSummary(sum)
      setScriptsLoadState('ready')
      if (rows.length > 0) {
        setSelected((prev: any | null) => {
          const match = prev ? rows.find((r) => r.id === prev.id) : null
          return match || rows[0]
        })
        const validScriptIds = new Set(rows.map((r: any) => r.id))
        setCheckedIds((prev) => {
          let changed = false
          const next = new Set<number>()
          for (const id of prev) {
            if (validScriptIds.has(id)) next.add(id)
            else changed = true
          }
          return changed ? next : prev
        })
      } else {
        setSelected(null)
        setContent('')
        setCheckedIds(new Set())
      }
    } catch (e: unknown) {
      if (controller.signal.aborted) return
      if (generation !== loadGenerationRef.current) return
      setScriptsLoadState('error')
      throw e
    }
  }

  useEffect(() => {
    if (!project?.id) return
    // Always start clean with zero preselected cases and purge stale browser storage entries.
    clearStaleScriptSelections(project.id)
    prevCasesRef.current = { scopeKey: `${project?.id ?? 'none'}:${platform}`, ids: new Set() }
    setCasesScopeKey('')
    setSelected(null)
    setContent('')
    setCheckedIds(new Set())
    setCaseIds('')
    setModuleFilter('')
    setReadinessFilter('')
    setSearch('')
    setModule('')
    setCaseSearch('')
    setCaseModuleFilter('')
    setCaseApprovalFilter('')
    setCaseEligibilityFilter('')
    setCasePage(1)
    setAllCases([])
    setValidation(null)
    setMessage(null)
    load(platform, project.id).catch((e) => setError(String(e.message || e)))
    return () => {
      loadAbortRef.current?.abort()
      contentAbortRef.current?.abort()
    }
  }, [project?.id, platform])

  useEffect(() => {
    if (!selected?.id) {
      setContent('')
      return
    }
    contentAbortRef.current?.abort()
    const controller = new AbortController()
    contentAbortRef.current = controller
    const contentCacheKey = `${selected.id}:${selected.updated_at || selected.content_hash || ''}`
    const cached = scriptContentCacheRef.current.get(contentCacheKey)
    if (cached !== undefined) {
      setContent(cached)
      return () => controller.abort()
    }
    setContent('')
    api.script(Number(selected.id), controller.signal).then((detail) => {
      if (controller.signal.aborted) return
      const scriptContent = String(detail?.content || '')
      scriptContentCacheRef.current.set(contentCacheKey, scriptContent)
      setContent(scriptContent)
    }).catch((e: unknown) => {
      if (!controller.signal.aborted) setError(String((e as Error).message || e))
    })
    return () => controller.abort()
  }, [selected?.id, selected?.updated_at, selected?.content_hash])

  const availableModules = useMemo(() => {
    const mods = new Set<string>()
    for (const s of scripts) {
      if (s.module) mods.add(String(s.module))
    }
    for (const c of allCases) {
      if (c.module) mods.add(String(c.module))
    }
    return [...mods].sort()
  }, [scripts, allCases])

  const isCaseEligible = (tc: TestCase) =>
    (tc.approval_status || '').toLowerCase() === 'approved' &&
    tc.platform_automation?.[platform]?.status === 'Automatable' &&
    !tc.is_manual_only

  const eligibleCaseIdSet = useMemo(
    () => new Set(allCases.filter(isCaseEligible).map((tc) => tc.case_id)),
    [allCases],
  )

  const selectedCaseIdSet = useMemo(
    () => new Set(caseIds.split(',').map((s) => s.trim()).filter(Boolean)),
    [caseIds],
  )

  const currentScopeKey = `${project?.id ?? 'none'}:${platform}`
  const casesReadyForScope = !loadingCases && casesScopeKey === currentScopeKey

  const validSelectedCaseIds = useMemo(
    () => (casesReadyForScope ? [...selectedCaseIdSet].filter((id) => eligibleCaseIdSet.has(id)) : []),
    [casesReadyForScope, selectedCaseIdSet, eligibleCaseIdSet],
  )

  const invalidSelectedCaseIds = useMemo(
    () => (casesReadyForScope ? [...selectedCaseIdSet].filter((id) => !eligibleCaseIdSet.has(id)) : []),
    [casesReadyForScope, selectedCaseIdSet, eligibleCaseIdSet],
  )

  // Clear deleted or newly ineligible test cases from active selections when inventory reloads
  useEffect(() => {
    if (!casesReadyForScope) return
    const nextIds = new Set(allCases.map((tc) => tc.case_id))
    const prev = prevCasesRef.current
    if (prev.scopeKey === currentScopeKey && prev.ids.size > 0) {
      const removed = new Set([...prev.ids].filter((id) => !nextIds.has(id)))
      if (removed.size > 0) {
        setCaseIds((cur) => {
          const filtered = cur
            .split(',')
            .map((s) => s.trim())
            .filter((id) => id && !removed.has(id) && eligibleCaseIdSet.has(id))
          return filtered.join(',')
        })
      }
    }
    prevCasesRef.current = { scopeKey: currentScopeKey, ids: nextIds }
  }, [allCases, casesReadyForScope, currentScopeKey, eligibleCaseIdSet])

  const setSelectedCaseIdList = (ids: string[]) => {
    const unique = [...new Set(ids.map((s) => s.trim()).filter(Boolean))]
    setCaseIds(unique.join(','))
  }

  const toggleCaseSelection = (cid: string) => {
    const next = new Set(selectedCaseIdSet)
    if (next.has(cid)) next.delete(cid)
    else next.add(cid)
    setSelectedCaseIdList([...next])
  }

  const filteredProjectCases = useMemo(() => {
    const q = caseSearch.trim().toLowerCase()
    return allCases.filter((tc) => {
      if (caseModuleFilter && tc.module !== caseModuleFilter) return false
      if (caseApprovalFilter && (tc.approval_status || 'draft').toLowerCase() !== caseApprovalFilter) return false
      const elig = isCaseEligible(tc)
      if (caseEligibilityFilter === 'eligible' && !elig) return false
      if (caseEligibilityFilter === 'blocked' && elig && !(tc.blocking_reasons || []).length) return false
      if (!q) return true
      return (
        tc.case_id.toLowerCase().includes(q) ||
        (tc.title || '').toLowerCase().includes(q) ||
        (tc.module || '').toLowerCase().includes(q) ||
        (tc.screen_name || '').toLowerCase().includes(q)
      )
    })
  }, [allCases, caseSearch, caseModuleFilter, caseApprovalFilter, caseEligibilityFilter])

  const allEligibleFilteredIds = useMemo(
    () => filteredProjectCases.filter(isCaseEligible).map((tc) => tc.case_id),
    [filteredProjectCases],
  )

  const caseTotalPages = Math.max(1, Math.ceil(filteredProjectCases.length / CASE_PAGE_SIZE))
  const safeCasePage = Math.min(casePage, caseTotalPages)
  const pagedProjectCases = useMemo(
    () => filteredProjectCases.slice((safeCasePage - 1) * CASE_PAGE_SIZE, safeCasePage * CASE_PAGE_SIZE),
    [filteredProjectCases, safeCasePage],
  )

  const selectAllEligibleAcrossPages = () => {
    if (!allEligibleFilteredIds.length) return
    const allSelected = allEligibleFilteredIds.every((id) => selectedCaseIdSet.has(id))
    if (allSelected) {
      const next = [...selectedCaseIdSet].filter((id) => !allEligibleFilteredIds.includes(id))
      setSelectedCaseIdList(next)
    } else {
      setSelectedCaseIdList([...selectedCaseIdSet, ...allEligibleFilteredIds])
    }
  }

  const isScriptExecutable = (s: any) =>
    Boolean(s?.syntax_valid) &&
    !s?.manual_only &&
    s?.readiness_status !== 'Blocked' &&
    s?.readiness_status !== 'No Automated UI Coverage' &&
    (s?.readiness_status === 'Design Ready / Pending Runtime Validation' ||
      s?.readiness_status === 'Ready for Execution' ||
      s?.readiness_status === 'Runtime Verified')

  const clientCounts = useMemo(() => {
    let designReady = 0
    let ready = 0
    let draft = 0
    let pendingDevId = 0
    let blocked = 0
    let noUiCoverage = 0
    let runtimeVerified = 0
    let notApplicable = 0
    for (const s of scripts) {
      if (s.readiness_status === 'Runtime Verified') runtimeVerified += 1
      else if (s.readiness_status === 'Ready for Execution') ready += 1
      else if (s.readiness_status === 'Design Ready / Pending Runtime Validation') designReady += 1
      else if (s.readiness_status === 'No Automated UI Coverage') noUiCoverage += 1
      else if (s.readiness_status === 'Pending Developer ID Implementation') pendingDevId += 1
      else if (s.readiness_status === 'Not Applicable (Platform Mismatch)') notApplicable += 1
      else if (s.readiness_status === 'Blocked' || !s.syntax_valid) blocked += 1
      else if (s.readiness_status === 'Draft') draft += 1
    }
    return { total: scripts.length, designReady, ready, draft, pendingDevId, blocked, noUiCoverage, runtimeVerified, notApplicable }
  }, [scripts])

  const counts = clientCounts

  const showRuntimeVerifiedKpi =
    scriptsLoadState === 'loading' || scriptsLoadState === 'error' || counts.runtimeVerified > 0
  const showNoUiCoverageKpi =
    scriptsLoadState === 'loading' || scriptsLoadState === 'error' || counts.noUiCoverage > 0
  const showNotApplicableKpi = scriptsLoadState === 'loading' || scriptsLoadState === 'error' || counts.notApplicable > 0
  const optionalKpiCount = Number(showRuntimeVerifiedKpi) + Number(showNoUiCoverageKpi) + Number(showNotApplicableKpi)
  const kpiColumnClass = ({
    0: 'grid-cols-2 sm:grid-cols-3 lg:grid-cols-6',
    1: 'grid-cols-2 sm:grid-cols-3 lg:grid-cols-7',
    2: 'grid-cols-2 sm:grid-cols-3 lg:grid-cols-8',
    3: 'grid-cols-2 sm:grid-cols-3 lg:grid-cols-9',
  } as const)[optionalKpiCount as 0 | 1 | 2 | 3]

  const filteredScripts = useMemo(() => {
    const q = search.trim().toLowerCase()
    return scripts.filter((s) => {
      if (readinessFilter && (s.readiness_status || 'Draft') !== readinessFilter) return false
      if (moduleFilter && String(s.module || '') !== moduleFilter) return false
      if (!q) return true
      return (
        String(s.case_id || '').toLowerCase().includes(q) ||
        String(s.case_title || '').toLowerCase().includes(q) ||
        String(s.module || '').toLowerCase().includes(q) ||
        String(s.script_kind || '').toLowerCase().includes(q) ||
        String(s.file_path || '').toLowerCase().includes(q)
      )
    })
  }, [scripts, search, readinessFilter, moduleFilter])

  const downloadParams = new URLSearchParams({ platform })
  const downloadIds = checkedIds.size ? [...checkedIds] : filteredScripts.map((script) => script.id)
  if (checkedIds.size || filteredScripts.length !== scripts.length) {
    downloadParams.set('ids', downloadIds.join(','))
  }

  const toggleChecked = (id: number) => {
    setCheckedIds((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const toggleAllVisible = () => {
    const visibleEligible = filteredScripts.filter(isScriptExecutable).map((s) => s.id)
    if (!visibleEligible.length) return
    const allChecked = visibleEligible.every((id) => checkedIds.has(id))
    setCheckedIds((prev) => {
      const next = new Set(prev)
      if (allChecked) visibleEligible.forEach((id) => next.delete(id))
      else visibleEligible.forEach((id) => next.add(id))
      return next
    })
  }

  const executeHandoff = async (
    scope: 'selected' | 'module' | 'all',
    opts?: { scriptIds?: number[]; caseIds?: string[]; module?: string },
  ) => {
    if (!project) return
    const sIds = scope === 'selected' ? opts?.scriptIds || [...checkedIds] : undefined
    const cIds = scope === 'selected' ? opts?.caseIds : undefined
    const mod = scope === 'module' ? opts?.module || moduleFilter || module : undefined
    if (scope === 'selected' && (!sIds || sIds.length === 0) && (!cIds || cIds.length === 0)) {
      setError('Select at least one script to execute.')
      return
    }
    if (scope === 'module' && !mod) {
      setError('Select a module first to run Execute Module.')
      return
    }
    setBusy(true)
    setError(null)
    setMessage(null)
    try {
      const prepared = await api.prepareExecution({
        scope,
        platform,
        script_ids: sIds,
        case_ids: cIds,
        module: mod,
        auto_generate_missing: true,
        require_approved: false,
      })
      if (!prepared.executable_case_ids.length) {
        setMessage(`${prepared.message} No executable scripts matched this selection.`)
        return
      }
      navigate('/execution', {
        state: buildExecutionNavState({
          projectId: project.id,
          platform,
          scope,
          source: 'scripts',
          caseIds: prepared.executable_case_ids,
          scriptIds: prepared.executable_script_ids,
          module: mod,
          summaryMessage: prepared.message,
        }),
      })
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const generate = async (mode: 'selected' | 'module' | 'bulk' | 'invalid') => {
    setBusy(true)
    setMessage(null)
    setError(null)
    try {
      const body: any = { platform, platforms: ['android', 'ios'] }
      let label = 'Generating platform-eligible Appium Python scripts (Android + iOS)…'
      let detail = 'Compiling test steps, Figma locators, and assertions'
      if (mode === 'selected') {
        const ids =
          validSelectedCaseIds.length > 0
            ? validSelectedCaseIds
            : caseIds
                .split(',')
                .map((s) => s.trim())
                .filter(Boolean)
        if (!ids.length) {
          setMessage('Select at least one approved, automation-eligible case.')
          return
        }
        body.case_ids = ids
        label = `Generating ${ids.length} selected script(s) (${platform.toUpperCase()})…`
      }
      if (mode === 'module') {
        body.module = module
        label = `Generating scripts for module "${module}" (${platform.toUpperCase()})…`
      }
      if (mode === 'bulk') {
        body.bulk_all = true
        label = `Generating all eligible scripts (${platform.toUpperCase()})…`
        detail = 'Compiling all approved cases and running static syntax + locator validation'
      }
      if (mode === 'invalid') {
        const report = await api.scriptValidation({ platform })
        setValidation(report)
        const invalidIds = (report.items || [])
          .filter((item: { syntax_valid: boolean }) => !item.syntax_valid)
          .map((item: { case_id: string }) => item.case_id)
        if (!invalidIds.length) {
          setMessage('No invalid scripts to regenerate.')
          return
        }
        body.case_ids = invalidIds
        body.platforms = [platform]
        label = `Regenerating ${invalidIds.length} invalid script(s) (${platform.toUpperCase()})…`
      }
      setGenProgress({ label, detail })
      const rows = await api.generateScripts(body)
      if (rows.length) {
        const groups = rows.reduce((acc: Record<string, any[]>, row: any) => ((acc[row.platform] ||= []).push(row), acc), {})
        const reports = await Promise.all(Object.entries(groups).map(async ([plat, platRows]) => ({
          platform: plat,
          report: await api.scriptValidation({ platform: plat, ids: (platRows as any[]).map((row) => row.id), simulate: false }),
        })))
        const reportItems = reports.flatMap(({ report }) => report.items || [])
        setValidation({ total: reportItems.length, items: reportItems })
        const valid = reportItems.filter((item: { syntax_valid: boolean }) => item.syntax_valid).length
        setMessage(`Checked ${reportItems.length} script(s) across ${Object.keys(groups).join(' + ')}. ${valid} passed static validation.`)
      } else {
        setMessage('No eligible scripts matched the generation request.')
      }
      if (project?.id) await load(platform, project.id)
      if (rows[0]) setSelected(rows[0])
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
      setGenProgress(null)
    }
  }

  const validateAll = async () => {
    setBusy(true)
    setError(null)
    try {
      const targetIds =
        checkedIds.size > 0
          ? [...checkedIds]
          : search.trim() || readinessFilter || moduleFilter
            ? filteredScripts.map((s) => s.id)
            : undefined
      const report = await api.scriptValidation({ platform, ids: targetIds, simulate: true })
      setValidation(report)
      const vs = report.validation_summary || {}
      setMessage(
        `Validated ${report.total} script(s) · Static Valid: ${vs.static_valid ?? 0} · Logic Valid: ${vs.logic_valid ?? 0} · ` +
          `Offline Sim Passed: ${vs.offline_simulation_passed ?? 0} · Design Ready: ${vs.design_ready ?? 0} · ` +
          `Pending Dev ID: ${vs.pending_developer_id ?? 0} · Failed: ${vs.validation_failed ?? 0}`,
      )
      if (project?.id) await load(platform, project.id)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const fixAndRevalidate = async () => {
    setBusy(true)
    setError(null)
    try {
      const targetIds = checkedIds.size > 0 ? [...checkedIds] : undefined
      const res = await api.fixRevalidateScripts({ platform, script_ids: targetIds })
      setValidation(res.report)
      const vs = res.report?.validation_summary || {}
      setMessage(
        `Fix & Revalidate inspected ${res.inspected} script(s): fixed ${res.fixed_count} defective script(s) ` +
          `(failed ${res.before_failed} → ${res.after_failed}) · Static: ${vs.static_valid ?? 0} · Logic: ${vs.logic_valid ?? 0} · ` +
          `Offline Sim: ${vs.offline_simulation_passed ?? 0}${res.skipped_manual_edit_case_ids?.length ? ` · Manual edits preserved: ${res.skipped_manual_edit_case_ids.length}` : ''}`,
      )
      if (project?.id) await load(platform, project.id)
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
      const report = await api.scriptValidation({ ids: [selected.id], simulate: true })
      const item = report.items?.[0]
      setValidation(report)
      setMessage(
        item?.defects?.length
          ? `${selected.case_id} (${item.validation_status}) · ${item.defects.map((d: any) => `${d.code}${d.line ? `@L${d.line}` : ''}: ${d.message}`).join('; ')}`
          : `${selected.case_id} · ${item?.validation_status ?? selected.readiness_status} (Static OK · Logic OK · Offline Sim ${item?.offline_simulation_passed ? 'Passed' : 'Skipped'})`,
      )
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    }
  }

  const viewScript = (s: any) => {
    setSelected(s)
    setEditorMode('preview')
  }

  const issuesById = new Map<number, string[]>((validation?.items || []).map((i: any) => [i.script_id, i.issues]))
  const validationItemById = new Map<number, any>((validation?.items || []).map((i: any) => [i.script_id, i]))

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
      const contentCacheKey = `${updated.id}:${updated.updated_at || updated.content_hash || ''}`
      scriptContentCacheRef.current.set(contentCacheKey, String(updated.content || content))
      setSelected(updated)
      setContent(String(updated.content || content))
      setMessage(updated.syntax_valid ? 'Saved edits — Python AST syntax valid.' : `Saved — ${updated.syntax_message}`)
      setValidation(await api.scriptValidation({ ids: [updated.id] }))
      if (project?.id) await load(platform, project.id)
    } catch (e: unknown) {
      setError(String((e as Error).message || e))
    } finally {
      setBusy(false)
    }
  }

  const selectedSemantic = selected ? parseSemantic(selected.semantic_json) : null
  const selectedIssues = selected ? issuesById.get(selected.id) || [] : []
  const selectedValItem = selected ? validationItemById.get(selected.id) || null : null

  return (
    <div className="space-y-6">
      <PageHeader
        title="Automation Scripts"
        subtitle={
          <>
            Executable Appium Python suite for{' '}
            <span className="font-semibold text-navy-950 dark:text-white">{project?.name}</span>
            {summary && (
              <>
                {' '}
                · {summary.unique_cases_with_scripts} unique case(s) with scripts ({summary.android_scripts} Android ·{' '}
                {summary.ios_scripts} iOS · {summary.total_script_files} total files)
              </>
            )}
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
              {validation ? 'Revalidate Scripts' : 'Validate Scripts'}
            </Button>
            <Button size="sm" variant="secondary" disabled={busy} onClick={fixAndRevalidate}>
              <RefreshCw className="h-3.5 w-3.5" />
              Fix &amp; Revalidate
            </Button>
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => generate('bulk')}>
              <Sparkles className="h-3.5 w-3.5" />
              Generate All
            </Button>
            {checkedIds.size > 0 && (
              <Button size="sm" variant="accent" disabled={busy} onClick={() => executeHandoff('selected')}>
                <Play className="h-3.5 w-3.5" />
                Execute Selected ({checkedIds.size})
              </Button>
            )}
            <Button
              size="sm"
              variant={checkedIds.size > 0 ? 'secondary' : 'accent'}
              disabled={busy || scriptsLoadState !== 'ready' || scripts.length === 0}
              title={
                scriptsLoadState === 'error'
                  ? 'Scripts failed to load — retry before executing'
                  : scripts.length === 0
                    ? 'No generated scripts yet — click Generate All first'
                    : undefined
              }
              onClick={() => executeHandoff('all')}
            >
              <Play className="h-3.5 w-3.5" />
              Execute All
            </Button>
          </>
        }
      />

      <GenerationProgressBanner
        active={busy && !!genProgress}
        label={genProgress?.label || 'Generating scripts…'}
        detail={genProgress?.detail}
      />
      {error && <AlertBanner tone="error" message={error} />}
      {message && <AlertBanner tone="info" message={message} />}

      {/* Readiness KPI Strip */}
      <div className={cn('grid gap-3', kpiColumnClass)}>
        <KpiCard
          label="Total Scripts"
          value={scriptsLoadState === 'loading' ? '…' : scriptsLoadState === 'error' ? '—' : counts.total}
          hint={scriptsLoadState === 'error' ? 'Load failed — retry' : `${platform.toUpperCase()} Appium Python`}
          icon={<FileCode2 className="h-4 w-4" />}
          onClick={() => setReadinessFilter('')}
          active={readinessFilter === ''}
        />
        <KpiCard
          label="Design Ready"
          value={scriptsLoadState === 'loading' ? '…' : scriptsLoadState === 'error' ? '—' : counts.designReady}
          hint="Pending runtime validation (no device needed)"
          tone="accent"
          onClick={() =>
            setReadinessFilter(
              readinessFilter === 'Design Ready / Pending Runtime Validation'
                ? ''
                : 'Design Ready / Pending Runtime Validation',
            )
          }
          active={readinessFilter === 'Design Ready / Pending Runtime Validation'}
        />
        <KpiCard
          label="Ready for Execution"
          value={scriptsLoadState === 'loading' ? '…' : scriptsLoadState === 'error' ? '—' : counts.ready}
          hint="Syntax OK + approved Figma/dev locators (controlled runtime validation allowed)"
          tone="pass"
          onClick={() => setReadinessFilter(readinessFilter === 'Ready for Execution' ? '' : 'Ready for Execution')}
          active={readinessFilter === 'Ready for Execution'}
        />
        <KpiCard
          label="Draft"
          value={scriptsLoadState === 'loading' ? '…' : scriptsLoadState === 'error' ? '—' : counts.draft}
          hint="Generated, not yet readiness-cleared"
          onClick={() => setReadinessFilter(readinessFilter === 'Draft' ? '' : 'Draft')}
          active={readinessFilter === 'Draft'}
        />
        {showRuntimeVerifiedKpi && (
          <KpiCard
            label="Runtime Verified"
            value={scriptsLoadState === 'loading' ? '…' : scriptsLoadState === 'error' ? '—' : counts.runtimeVerified}
            hint="Passed on physical device"
            tone="pass"
            onClick={() => setReadinessFilter(readinessFilter === 'Runtime Verified' ? '' : 'Runtime Verified')}
            active={readinessFilter === 'Runtime Verified'}
          />
        )}
        <KpiCard
          label="Pending Dev ID"
          value={scriptsLoadState === 'loading' ? '…' : scriptsLoadState === 'error' ? '—' : counts.pendingDevId}
          hint="Awaiting developer Automation IDs"
          tone={counts.pendingDevId > 0 ? 'blocked' : 'default'}
          onClick={() =>
            setReadinessFilter(
              readinessFilter === 'Pending Developer ID Implementation'
                ? ''
                : 'Pending Developer ID Implementation',
            )
          }
          active={readinessFilter === 'Pending Developer ID Implementation'}
        />
        <KpiCard
          label="Blocked"
          value={scriptsLoadState === 'loading' ? '…' : scriptsLoadState === 'error' ? '—' : counts.blocked}
          hint="Missing Figma IDs, path, or syntax error"
          tone={counts.blocked > 0 ? 'fail' : 'default'}
          onClick={() => setReadinessFilter(readinessFilter === 'Blocked' ? '' : 'Blocked')}
          active={readinessFilter === 'Blocked'}
        />
        {showNoUiCoverageKpi && (
          <KpiCard
            label="No UI Coverage"
            value={scriptsLoadState === 'loading' ? '…' : scriptsLoadState === 'error' ? '—' : counts.noUiCoverage}
            hint="0 locator-supported UI elements"
            onClick={() =>
              setReadinessFilter(
                readinessFilter === 'No Automated UI Coverage' ? '' : 'No Automated UI Coverage',
              )
            }
            active={readinessFilter === 'No Automated UI Coverage'}
          />
        )}
        {showNotApplicableKpi && (
          <KpiCard
            label="Not Applicable"
            value={scriptsLoadState === 'loading' ? '…' : scriptsLoadState === 'error' ? '—' : counts.notApplicable}
            hint="Opposite platform; skipped only during execution"
            onClick={() => setReadinessFilter(readinessFilter === 'Not Applicable (Platform Mismatch)' ? '' : 'Not Applicable (Platform Mismatch)')}
            active={readinessFilter === 'Not Applicable (Platform Mismatch)'}
          />
        )}
      </div>

      {/* Targeted Generation Controls */}
      <SectionCard
        title="Targeted Script Generation & Exports"
        actions={
          <div className="flex items-center gap-2 text-xs">
            {downloadIds.length > 0 && (
              <>
                <a
                  className="inline-flex items-center gap-1 rounded-lg border border-border bg-surface px-2.5 py-1 font-medium text-accent hover:border-accent/60"
                  href={withProject(`/api/scripts/export/zip?${downloadParams}`)}
                >
                  <Download className="h-3.5 w-3.5" />
                  {checkedIds.size ? `Download Selected (${checkedIds.size}) ZIP` : 'Download Scripts (.zip)'}
                </a>
                <a
                  className="inline-flex items-center gap-1 rounded-lg border border-border bg-surface px-2.5 py-1 font-medium text-accent hover:border-accent/60"
                  href={withProject(`/api/reports/scripts/download?${downloadParams}`)}
                >
                  <Download className="h-3.5 w-3.5" />
                  Validation CSV
                </a>
              </>
            )}
          </div>
        }
        bodyClassName="p-4"
      >
        <div className="grid md:grid-cols-2 gap-3">
          <div className="flex items-end gap-2">
            <div className="flex-1 space-y-1">
              <label className="text-xs font-semibold text-muted">Case IDs (optional for targeted regeneration)</label>
              <Input
                value={caseIds}
                onChange={(e) => setCaseIds(e.target.value)}
                placeholder="e.g. AUTO-UI-0001, AUTO-UI-0002"
              />
              {invalidSelectedCaseIds.length > 0 && (
                <p className="text-[11px] text-amber-700 dark:text-amber-300">
                  {invalidSelectedCaseIds.length} selected case(s) are ineligible and will not generate.
                </p>
              )}
            </div>
            <Button
              disabled={busy || !casesReadyForScope || validSelectedCaseIds.length === 0}
              title={
                !casesReadyForScope
                  ? 'Loading test case inventory…'
                  : validSelectedCaseIds.length === 0
                    ? 'Select at least one approved, automation-eligible case'
                    : undefined
              }
              onClick={() => generate('selected')}
            >
              Generate Selected
              {validSelectedCaseIds.length > 0 ? ` (${validSelectedCaseIds.length})` : ''}
            </Button>
          </div>
          <div className="flex items-end gap-2">
            <div className="flex-1 space-y-1">
              <label className="text-xs font-semibold text-muted">Module</label>
              <select
                aria-label="Select module for generation or execution"
                className="h-9 w-full rounded-lg border border-border bg-surface px-3 text-sm"
                value={module}
                onChange={(e) => {
                  setModule(e.target.value)
                  setModuleFilter(e.target.value)
                }}
              >
                <option value="">All modules ({availableModules.length})</option>
                {availableModules.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            </div>
            <Button
              variant="secondary"
              disabled={busy || !module}
              title={!module ? 'Select a specific module to generate module scripts' : undefined}
              onClick={() => generate('module')}
            >
              Generate Module
            </Button>
            <Button
              variant="accent"
              disabled={busy || !module}
              title={!module ? 'Select a specific module to execute module scripts' : undefined}
              onClick={() => executeHandoff('module', { module })}
            >
              <Play className="h-3.5 w-3.5" />
              Execute Module
            </Button>
          </div>
        </div>

        {/* Create Script — Test Case Selection across all pages */}
        <div className="mt-4 pt-4 border-t border-border space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h4 className="text-xs font-semibold text-navy-950 dark:text-white">
                Create Script — Test Case Selection ({filteredProjectCases.length} of {allCases.length} case(s))
              </h4>
              <p className="text-[11px] text-muted">
                All approved, automation-eligible cases are selectable across every page. Blocked cases display exact blocking reasons.
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                size="sm"
                variant="secondary"
                disabled={busy || loadingCases || allEligibleFilteredIds.length === 0}
                onClick={selectAllEligibleAcrossPages}
              >
                {allEligibleFilteredIds.length > 0 && allEligibleFilteredIds.every((id) => selectedCaseIdSet.has(id))
                  ? `Deselect All Eligible (${allEligibleFilteredIds.length})`
                  : `Select All Eligible (${allEligibleFilteredIds.length})`}
              </Button>
              {selectedCaseIdSet.size > 0 && (
                <Button size="sm" variant="ghost" onClick={() => setSelectedCaseIdList([])}>
                  Clear ({selectedCaseIdSet.size})
                </Button>
              )}
              <Button
                size="sm"
                variant="ghost"
                disabled={loadingCases || !project?.id}
                onClick={() => project?.id && fetchAllProjectCases(
                  platform, project.id, loadGenerationRef.current, loadAbortRef.current?.signal, true,
                )}
              >
                <RefreshCw className={cn('h-3.5 w-3.5', loadingCases && 'animate-spin')} />
                Sync
              </Button>
            </div>
          </div>

          <div className="grid grid-cols-2 md:grid-cols-4 gap-2">
            <Input
              className="h-8 text-xs"
              placeholder="Search case ID, title, screen…"
              value={caseSearch}
              onChange={(e) => {
                setCaseSearch(e.target.value)
                setCasePage(1)
              }}
            />
            <select
              aria-label="Filter create-script test cases by module"
              className="h-8 rounded-lg border border-border bg-surface px-2.5 text-xs"
              value={caseModuleFilter}
              onChange={(e) => {
                setCaseModuleFilter(e.target.value)
                setCasePage(1)
              }}
            >
              <option value="">All modules ({availableModules.length})</option>
              {availableModules.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
            <select
              aria-label="Filter create-script test cases by approval"
              className="h-8 rounded-lg border border-border bg-surface px-2.5 text-xs"
              value={caseApprovalFilter}
              onChange={(e) => {
                setCaseApprovalFilter(e.target.value)
                setCasePage(1)
              }}
            >
              <option value="">All approvals</option>
              <option value="approved">Approved</option>
              <option value="draft">Draft</option>
              <option value="rejected">Rejected</option>
            </select>
            <select
              aria-label="Filter create-script test cases by eligibility"
              className="h-8 rounded-lg border border-border bg-surface px-2.5 text-xs"
              value={caseEligibilityFilter}
              onChange={(e) => {
                setCaseEligibilityFilter(e.target.value)
                setCasePage(1)
              }}
            >
              <option value="">All eligibility</option>
              <option value="eligible">Eligible (Approved + Automatable)</option>
              <option value="blocked">Blocked / Ineligible</option>
            </select>
          </div>

          <div className="overflow-x-auto rounded-lg border border-border max-h-72 overflow-y-auto">
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 bg-surface-muted/95 backdrop-blur border-b border-border text-[11px] text-muted">
                <tr>
                  <th className="py-2 pl-3 pr-2 w-8">Sel</th>
                  <th className="py-2 pr-3">Case ID</th>
                  <th className="py-2 pr-3">Title</th>
                  <th className="py-2 pr-3">Module</th>
                  <th className="py-2 pr-3">Approval</th>
                  <th className="py-2 pr-3">Script</th>
                  <th className="py-2 pr-3">Eligibility / Blocking Reasons</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border">
                {loadingCases && pagedProjectCases.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="py-6 text-center text-muted">
                      Loading project test cases…
                    </td>
                  </tr>
                ) : pagedProjectCases.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="py-6 text-center text-muted">
                      No test cases match these filters.
                    </td>
                  </tr>
                ) : (
                  pagedProjectCases.map((tc) => {
                    const eligible = isCaseEligible(tc)
                    const reasons = tc.blocking_reasons || []
                    const checked = selectedCaseIdSet.has(tc.case_id)
                    return (
                      <tr
                        key={tc.case_id}
                        className={cn(
                          'hover:bg-slate-50/70 dark:hover:bg-slate-900/40',
                          !eligible && 'opacity-75',
                        )}
                      >
                        <td className="py-2 pl-3 pr-2">
                          <input
                            type="checkbox"
                            aria-label={`Select ${tc.case_id}`}
                            disabled={!eligible}
                            checked={checked}
                            onChange={() => toggleCaseSelection(tc.case_id)}
                            title={
                              eligible
                                ? `Select ${tc.case_id} for script generation`
                                : reasons.join('; ') || 'Only approved, automation-eligible cases can be selected'
                            }
                          />
                        </td>
                        <td className="py-2 pr-3 font-mono font-semibold whitespace-nowrap">{tc.case_id}</td>
                        <td className="py-2 pr-3 max-w-xs truncate" title={tc.title || ''}>
                          {tc.title || 'Untitled case'}
                        </td>
                        <td className="py-2 pr-3 text-muted whitespace-nowrap">{tc.module || '—'}</td>
                        <td className="py-2 pr-3 whitespace-nowrap">
                          <Badge
                            className={statusBadge(
                              tc.approval_status === 'approved'
                                ? 'passed'
                                : tc.approval_status === 'rejected'
                                  ? 'failed'
                                  : 'pending',
                            )}
                          >
                            {tc.approval_status || 'draft'}
                          </Badge>
                        </td>
                        <td className="py-2 pr-3 whitespace-nowrap">
                          <Badge className={statusBadge(tc.has_platform_script ? 'passed' : 'skipped')}>
                            {tc.has_platform_script ? 'Scripted' : 'None'}
                          </Badge>
                        </td>
                        <td className="py-2 pr-3 text-[11px]">
                          {reasons.length > 0 ? (
                            <span className="text-amber-700 dark:text-amber-300 font-medium">
                              {reasons.join(' · ')}
                            </span>
                          ) : (
                            <span className="text-emerald-700 dark:text-emerald-300 font-medium">
                              Eligible for script generation
                            </span>
                          )}
                        </td>
                      </tr>
                    )
                  })
                )}
              </tbody>
            </table>
          </div>

          <div className="flex items-center justify-between text-[11px] text-muted">
            <span>
              Page {safeCasePage} of {caseTotalPages} · {filteredProjectCases.length} case(s) ·{' '}
              {selectedCaseIdSet.size} selected
            </span>
            <div className="flex items-center gap-1.5">
              <Button
                size="sm"
                variant="secondary"
                disabled={safeCasePage <= 1}
                onClick={() => setCasePage((p) => Math.max(1, p - 1))}
              >
                Prev
              </Button>
              <Button
                size="sm"
                variant="secondary"
                disabled={safeCasePage >= caseTotalPages}
                onClick={() => setCasePage((p) => Math.min(caseTotalPages, p + 1))}
              >
                Next
              </Button>
            </div>
          </div>
        </div>
      </SectionCard>

      {/* Master-Detail Code Workspace */}
      <div className="grid xl:grid-cols-12 gap-4">
        <SectionCard
          className="xl:col-span-5"
          title={`Scripts (${filteredScripts.length})`}
          actions={
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={toggleAllVisible}
                className="text-[11px] font-semibold text-accent hover:underline whitespace-nowrap"
              >
                {checkedIds.size > 0 ? `Clear (${checkedIds.size})` : 'Select Eligible'}
              </button>
              <div className="relative w-40">
                <Search className="h-3.5 w-3.5 text-muted absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
                <Input
                  className="h-8 pl-8 text-xs"
                  placeholder="Filter scripts…"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
              </div>
            </div>
          }
          bodyClassName="p-0"
        >
          {filteredScripts.length === 0 ? (
            <div className="p-6">
              {scripts.length > 0 && (search.trim() || readinessFilter || moduleFilter) ? (
                <EmptyState
                  icon={<Code2 className="h-7 w-7" />}
                  title="No scripts match these filters"
                  description={`This project has ${scripts.length} ${platform.toUpperCase()} script(s), but none match the active readiness, module, or search filter.`}
                  action={
                    <Button
                      variant="secondary"
                      onClick={() => {
                        setSearch('')
                        setReadinessFilter('')
                        setModuleFilter('')
                      }}
                    >
                      Clear All Filters
                    </Button>
                  }
                />
              ) : (
                <EmptyState
                  icon={<Code2 className="h-7 w-7" />}
                  title="No scripts available"
                  description="Generate Appium Python scripts from your approved test cases above."
                />
              )}
            </div>
          ) : (
            <div className="max-h-[68vh] overflow-y-auto divide-y divide-border/70">
              {filteredScripts.map((s) => {
                const sem = parseSemantic(s.semantic_json)
                const isSelected = selected?.id === s.id
                const isChecked = checkedIds.has(s.id)
                const canExec = isScriptExecutable(s)
                const issueCount = issuesById.get(s.id)?.length
                return (
                  <div
                    key={s.id}
                    className={cn(
                      'w-full px-3 py-2.5 transition flex items-center gap-2.5 hover:bg-slate-50/70 dark:hover:bg-slate-900/40',
                      isSelected && 'bg-blue-50/60 dark:bg-blue-950/30 border-l-2 border-l-accent',
                    )}
                  >
                    <input
                      type="checkbox"
                      aria-label={`Select script ${s.case_id}`}
                      checked={isChecked}
                      disabled={!canExec}
                      onChange={() => toggleChecked(s.id)}
                      className="shrink-0"
                    />
                    <button
                      type="button"
                      onClick={() => viewScript(s)}
                      className="min-w-0 flex-1 text-left space-y-1"
                    >
                      <div className="flex items-center gap-2 flex-wrap">
                        {s.sequence_index != null && (
                          <span className="text-[10px] font-mono text-muted">#{s.sequence_index}</span>
                        )}
                        <span className="font-mono text-xs font-bold text-navy-950 dark:text-white">{s.case_id}</span>
                        {s.module && (
                          <span className="rounded bg-slate-100 dark:bg-slate-800 px-1.5 py-0.5 text-[10px] font-medium text-muted">
                            {s.module}
                          </span>
                        )}
                        <span className="text-[11px] text-muted">{s.script_kind}</span>
                      </div>
                      {s.case_title && (
                        <div className="text-[11px] text-navy-900/80 dark:text-slate-300 truncate">{s.case_title}</div>
                      )}
                      <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted tabular-nums">
                        <span>{sem ? `${sem.action_count ?? 0} actions · ${sem.assertion_count ?? 0} assertions` : '—'}</span>
                        {s.manual_only && <span className="text-amber-700 font-semibold">· Manual-only</span>}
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
                    </button>
                    <div className="flex flex-col items-end gap-1 shrink-0">
                      <div className="flex items-center gap-1">
                        <Badge className={statusBadge(s.syntax_valid ? 'passed' : 'failed')}>
                          {s.syntax_valid ? 'AST OK' : 'Invalid'}
                        </Badge>
                        <Button
                          size="sm"
                          variant={canExec ? 'accent' : 'ghost'}
                          disabled={busy || !canExec}
                          onClick={() => executeHandoff('selected', { scriptIds: [s.id], caseIds: [s.case_id] })}
                          title={
                            canExec
                              ? `Execute ${s.case_id} (${platform.toUpperCase()})`
                              : s.manual_only
                                ? 'Manual-only case (excluded from automation)'
                                : 'Script is blocked; fix missing Figma IDs or syntax issues first'
                          }
                        >
                          <Play className="h-3 w-3" />
                          Execute
                        </Button>
                      </div>
                      <Badge
                        className={
                          s.readiness_status === 'Design Ready / Pending Runtime Validation'
                            ? 'bg-sky-100 text-sky-900 dark:bg-sky-950 dark:text-sky-200 border border-sky-300/60'
                            : statusBadge(
                                s.readiness_status === 'Ready for Execution' ||
                                  s.readiness_status === 'Runtime Verified'
                                  ? 'passed'
                                  : s.readiness_status === 'Blocked'
                                    ? 'failed'
                                    : 'blocked',
                              )
                        }
                      >
                        {s.readiness_status === 'Design Ready / Pending Runtime Validation'
                          ? 'Design Ready'
                          : s.readiness_status || 'Draft'}
                      </Badge>
                    </div>
                  </div>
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
                <AiActionButton key={selected.id} module="script_review" action="validate_script" label="AI Review" body={{ script_id: selected.id }} />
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
                <Button
                  size="sm"
                  variant="accent"
                  disabled={busy || !isScriptExecutable(selected)}
                  onClick={() =>
                    executeHandoff('selected', { scriptIds: [selected.id], caseIds: [selected.case_id] })
                  }
                >
                  <Play className="h-3.5 w-3.5" />
                  Execute
                </Button>
                <Button size="sm" variant="secondary" onClick={validateSelected}>
                  Revalidate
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
              {selectedValItem && (
                <div className="rounded-xl border border-border bg-slate-50/70 dark:bg-slate-900/40 p-3 text-xs space-y-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold">Automatic Validation:</span>
                    <Badge className={selectedValItem.static_valid ? 'bg-emerald-50 text-emerald-700 border-emerald-200' : 'bg-red-50 text-red-700 border-red-200'}>
                      {selectedValItem.static_valid ? 'Static Valid' : 'Static Invalid'}
                    </Badge>
                    <Badge className={selectedValItem.logic_valid ? 'bg-emerald-50 text-emerald-700 border-emerald-200' : 'bg-red-50 text-red-700 border-red-200'}>
                      {selectedValItem.logic_valid ? 'Logic Valid' : 'Logic Invalid'}
                    </Badge>
                    <Badge className={selectedValItem.offline_simulation_passed ? 'bg-blue-50 text-blue-700 border-blue-200' : 'bg-amber-50 text-amber-700 border-amber-200'}>
                      {selectedValItem.offline_simulation_passed ? 'Offline Simulation Passed' : 'Offline Sim Failed'}
                    </Badge>
                    <Badge className="bg-slate-100 text-slate-700 border-slate-200 dark:bg-slate-800 dark:text-slate-200">
                      {selectedValItem.validation_status}
                    </Badge>
                  </div>
                  {(selectedValItem.defects || []).length > 0 && (
                    <ul className="space-y-1 text-[11px] text-amber-900 dark:text-amber-200">
                      {(selectedValItem.defects || []).map((d: any, idx: number) => (
                        <li key={idx}>
                          <span className="font-mono font-semibold">{d.code}{d.line ? ` (L${d.line})` : ''}:</span> {d.message}
                          {d.recommendation ? <span className="text-muted"> — {d.recommendation}</span> : null}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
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
                  {Array.isArray(selectedSemantic?.blocked_reasons) &&
                    selectedSemantic.blocked_reasons.map((br: string, idx: number) => (
                      <div key={`br-${idx}`} className="text-amber-900 dark:text-amber-200">
                        • {br}
                      </div>
                    ))}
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
