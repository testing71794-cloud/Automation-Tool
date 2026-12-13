import { useEffect, useMemo, useState } from 'react'
import {
  ChevronDown,
  ChevronRight,
  FileText,
  FolderTree,
  GitBranch,
  Layers,
  RefreshCw,
  Smartphone,
} from 'lucide-react'
import { api, type FigmaHierarchyResponse, type HierarchyScreenNode } from '@/lib/api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { cn } from '@/lib/utils'

type Props = {
  hierarchy: FigmaHierarchyResponse | null
  selectedScreenId: number | null
  checkedScreenIds: number[]
  onSelectScreen: (screenId: number) => void
  onToggleScreenCheck: (screenId: number) => void
  onSelectFlowScreens: (screenIds: number[]) => void
  onScreenRefreshed?: (screenId: number, result: any) => void
}

export function FigmaHierarchyTree({
  hierarchy,
  selectedScreenId,
  checkedScreenIds,
  onSelectScreen,
  onToggleScreenCheck,
  onSelectFlowScreens,
  onScreenRefreshed,
}: Props) {
  const [search, setSearch] = useState('')
  const [refreshingScreenId, setRefreshingScreenId] = useState<number | null>(null)
  const [refreshMsg, setRefreshMsg] = useState<{ screenId: number; ok: boolean; text: string } | null>(null)
  const [expandedModules, setExpandedModules] = useState<Record<string, boolean>>({})
  const [expandedFlows, setExpandedFlows] = useState<Record<string, boolean>>({})

  const handleRefreshScreen = async (screenId: number) => {
    setRefreshingScreenId(screenId)
    setRefreshMsg(null)
    try {
      const res = await api.refreshScreenFromFigma(screenId, { platform: 'android' })
      setRefreshMsg({
        screenId,
        ok: Boolean(res.ok),
        text: res.message || (res.ok ? 'Refreshed from live Figma.' : 'Refresh failed.'),
      })
      if (res.ok && onScreenRefreshed) onScreenRefreshed(screenId, res)
    } catch (e: unknown) {
      setRefreshMsg({ screenId, ok: false, text: String((e as Error).message || e) })
    } finally {
      setRefreshingScreenId(null)
    }
  }

  useEffect(() => {
    if (!hierarchy) return
    const nextMods: Record<string, boolean> = {}
    const nextFlows: Record<string, boolean> = {}
    for (const m of hierarchy.modules) {
      nextMods[m.module_key] = true
      for (const f of m.flows) {
        nextFlows[`${m.module_key}::${f.flow_key}`] = true
      }
    }
    setExpandedModules(nextMods)
    setExpandedFlows(nextFlows)
  }, [hierarchy])

  const checkedSet = useMemo(() => new Set(checkedScreenIds), [checkedScreenIds])
  const needle = search.trim().toLowerCase()

  const filteredModules = useMemo(() => {
    if (!hierarchy) return []
    if (!needle) return hierarchy.modules
    return hierarchy.modules
      .map((m) => {
        const modMatch = m.module_name.toLowerCase().includes(needle)
        const flows = m.flows
          .map((f) => {
            const flowMatch = f.flow_name.toLowerCase().includes(needle)
            const screens =
              modMatch || flowMatch
                ? f.screens
                : f.screens.filter(
                    (s) =>
                      (s.name || '').toLowerCase().includes(needle) ||
                      (s.display_name || '').toLowerCase().includes(needle) ||
                      (s.figma_node_id || '').toLowerCase().includes(needle) ||
                      (s.functional_module || '').toLowerCase().includes(needle),
                  )
            return screens.length > 0 ? { ...f, screens } : null
          })
          .filter(Boolean) as typeof m.flows
        return flows.length > 0 ? { ...m, flows } : null
      })
      .filter(Boolean) as typeof hierarchy.modules
  }, [hierarchy, needle])

  if (!hierarchy || hierarchy.modules.length === 0) {
    return null
  }

  const toggleAll = (open: boolean) => {
    const nextMods: Record<string, boolean> = {}
    const nextFlows: Record<string, boolean> = {}
    for (const m of hierarchy.modules) {
      nextMods[m.module_key] = open
      for (const f of m.flows) {
        nextFlows[`${m.module_key}::${f.flow_key}`] = open
      }
    }
    setExpandedModules(nextMods)
    setExpandedFlows(nextFlows)
  }

  return (
    <div className="rounded-xl border border-border bg-card p-4 space-y-3">
      {refreshMsg && (
        <div
          className={cn(
            'rounded-md border px-3 py-1.5 text-xs',
            refreshMsg.ok
              ? 'border-emerald-200 bg-emerald-50/60 text-emerald-900 dark:border-emerald-900/50 dark:bg-emerald-950/30 dark:text-emerald-200'
              : 'border-red-200 bg-red-50/60 text-red-900 dark:border-red-900/50 dark:bg-red-950/30 dark:text-red-200',
          )}
        >
          {refreshMsg.text}
        </div>
      )}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <FolderTree className="h-4 w-4 text-primary" />
          <h3 className="text-sm font-semibold text-foreground">
            Figma Module → Flow → Screen Hierarchy
          </h3>
          <Badge>
            {hierarchy.summary.module_count} module{hierarchy.summary.module_count === 1 ? '' : 's'}
          </Badge>
          <Badge>
            {hierarchy.summary.flow_count} flow{hierarchy.summary.flow_count === 1 ? '' : 's'}
          </Badge>
          <Badge>
            {hierarchy.summary.screen_count} screens · {hierarchy.summary.element_count} elements ·{' '}
            {hierarchy.summary.locator_count} locators
          </Badge>
        </div>
        <div className="flex items-center gap-2">
          <Input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Filter modules, flows, screens..."
            className="h-8 w-56 text-xs"
          />
          <Button size="sm" variant="secondary" onClick={() => toggleAll(true)}>
            Expand All
          </Button>
          <Button size="sm" variant="secondary" onClick={() => toggleAll(false)}>
            Collapse All
          </Button>
        </div>
      </div>

      <div className="space-y-2 max-h-[460px] overflow-y-auto pr-1">
        {filteredModules.map((mod) => {
          const modOpen = expandedModules[mod.module_key] ?? true
          return (
            <div key={mod.module_key} className="rounded-lg border border-border bg-muted/20">
              <button
                type="button"
                onClick={() =>
                  setExpandedModules((prev) => ({ ...prev, [mod.module_key]: !modOpen }))
                }
                className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left hover:bg-muted/40 rounded-t-lg"
              >
                <div className="flex items-center gap-2 min-w-0">
                  {modOpen ? (
                    <ChevronDown className="h-4 w-4 shrink-0 text-muted-foreground" />
                  ) : (
                    <ChevronRight className="h-4 w-4 shrink-0 text-muted-foreground" />
                  )}
                  <Layers className="h-4 w-4 shrink-0 text-primary" />
                  <span className="font-semibold text-sm truncate">{mod.module_name}</span>
                  {mod.module_node_id && (
                    <span className="text-[11px] font-mono text-muted-foreground">
                      {mod.module_node_id}
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-1.5 shrink-0 text-xs">
                  <Badge>{mod.flow_count} flows</Badge>
                  <Badge>{mod.screen_count} screens</Badge>
                  <Badge>{mod.element_count} elems</Badge>
                  <Badge>{mod.locator_count} IDs</Badge>
                </div>
              </button>

              {modOpen && (
                <div className="px-3 pb-3 pt-1 space-y-2">
                  {mod.flows.map((flow) => {
                    const fkey = `${mod.module_key}::${flow.flow_key}`
                    const flowOpen = expandedFlows[fkey] ?? true
                    const flowScreenIds = flow.screens.map((s) => s.id)
                    const allChecked =
                      flowScreenIds.length > 0 && flowScreenIds.every((id) => checkedSet.has(id))

                    return (
                      <div key={fkey} className="rounded-md border border-border/80 bg-card">
                        <div className="flex items-center justify-between gap-2 px-3 py-2 hover:bg-muted/30">
                          <div className="flex items-center gap-2 min-w-0">
                            <input
                              type="checkbox"
                              checked={allChecked}
                              onChange={() => onSelectFlowScreens(flowScreenIds)}
                              title="Select all screens in this flow"
                              className="h-3.5 w-3.5 rounded border-border"
                            />
                            <button
                              type="button"
                              onClick={() =>
                                setExpandedFlows((prev) => ({ ...prev, [fkey]: !flowOpen }))
                              }
                              className="flex items-center gap-1.5 text-left min-w-0"
                            >
                              {flowOpen ? (
                                <ChevronDown className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                              ) : (
                                <ChevronRight className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                              )}
                              <GitBranch className="h-3.5 w-3.5 shrink-0 text-sky-600 dark:text-sky-400" />
                              <span className="text-xs font-semibold truncate">{flow.flow_name}</span>
                              {flow.release_tag && (
                                <span className="text-[11px] text-muted-foreground truncate">
                                  ({flow.release_tag})
                                </span>
                              )}
                            </button>
                          </div>
                          <div className="flex items-center gap-1.5 shrink-0 text-[11px]">
                            <Badge>{flow.screen_count} screens</Badge>
                            <Badge>{flow.element_count} elems</Badge>
                            <Badge>{flow.locator_count} IDs</Badge>
                            {flow.test_case_count > 0 && (
                              <Badge>{flow.test_case_count} cases</Badge>
                            )}
                          </div>
                        </div>

                        {flowOpen && (
                          <div className="border-t border-border/60 divide-y divide-border/50">
                            {flow.screens.map((sc: HierarchyScreenNode) => {
                              const isSelected = selectedScreenId === sc.id
                              return (
                                <div
                                  key={sc.id}
                                  className={cn(
                                    'flex items-center justify-between gap-2 px-4 py-1.5 text-xs transition-colors',
                                    isSelected
                                      ? 'bg-primary/10 text-foreground'
                                      : 'hover:bg-muted/30',
                                  )}
                                >
                                  <div className="flex items-center gap-2 min-w-0">
                                    <input
                                      type="checkbox"
                                      checked={checkedSet.has(sc.id)}
                                      onChange={() => onToggleScreenCheck(sc.id)}
                                      className="h-3.5 w-3.5 rounded border-border"
                                    />
                                    <button
                                      type="button"
                                      onClick={() => onSelectScreen(sc.id)}
                                      className="flex items-center gap-2 text-left min-w-0"
                                    >
                                      <Smartphone className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
                                      {sc.screen_order != null && (
                                        <span className="text-[11px] font-mono text-muted-foreground w-5">
                                          #{sc.screen_order}
                                        </span>
                                      )}
                                      <span className="font-medium truncate">
                                        {sc.name || sc.display_name || sc.screen_code}
                                      </span>
                                      <span className="text-[10px] font-mono text-muted-foreground shrink-0">
                                        {sc.figma_node_id}
                                      </span>
                                    </button>
                                  </div>
                                  <div className="flex items-center gap-1.5 shrink-0">
                                    {sc.functional_module && (
                                      <Badge className="text-[10px] py-0">
                                        {sc.functional_module}
                                      </Badge>
                                    )}
                                    {sc.has_design_notes && (
                                      <span title="Has Figma UX Design Notes">
                                        <FileText className="h-3.5 w-3.5 text-amber-600 dark:text-amber-400" />
                                      </span>
                                    )}
                                    <span className="text-[11px] text-muted-foreground">
                                      {sc.element_count}e · {sc.locator_count}id
                                    </span>
                                    <button
                                      type="button"
                                      title="Refresh this screen from live Figma"
                                      disabled={refreshingScreenId === sc.id}
                                      onClick={(e) => {
                                        e.stopPropagation()
                                        handleRefreshScreen(sc.id)
                                      }}
                                      className="p-1 rounded hover:bg-muted/60 text-muted-foreground hover:text-primary disabled:opacity-50"
                                    >
                                      <RefreshCw className={cn('h-3 w-3', refreshingScreenId === sc.id && 'animate-spin')} />
                                    </button>
                                  </div>
                                </div>
                              )
                            })}
                          </div>
                        )}
                      </div>
                    )
                  })}
                </div>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}
