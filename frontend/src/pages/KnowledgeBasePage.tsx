import { useEffect, useState } from 'react'
import { BookOpen, RefreshCw, Search } from 'lucide-react'
import { api, type KnowledgeRecord } from '@/lib/api'
import { useProject } from '@/lib/project'
import { Input } from '@/components/ui/input'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { AlertBanner, EmptyState, PageHeader, SectionCard } from '@/components/ui/card'
import { FigmaReferenceDocsSection } from '@/components/FigmaReferenceDocsSection'
import { cn } from '@/lib/utils'

export function KnowledgeBasePage() {
  const { project } = useProject()
  const [items, setItems] = useState<KnowledgeRecord[]>([])
  const [total, setTotal] = useState(0)
  const [q, setQ] = useState('')
  const [scope, setScope] = useState('')
  const [selected, setSelected] = useState<KnowledgeRecord | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = async () => {
    if (!project?.id) return
    setError(null)
    const data = await api.knowledge({
      q: q || undefined,
      scope: scope || undefined,
      limit: 200,
    })
    setItems(data.items)
    setTotal(data.total)
    if (selected && !data.items.find((r) => r.id === selected.id)) {
      setSelected(data.items[0] ?? null)
    } else if (!selected && data.items.length) {
      setSelected(data.items[0])
    }
  }

  useEffect(() => {
    if (!project?.id) return
    load().catch((e) => setError(String(e.message || e)))
  }, [project?.id, q, scope])

  return (
    <div className="space-y-6">
      <PageHeader
        title="Knowledge Base"
        subtitle="Curated application behavior, DFD notes, and locator guidelines — global docs plus project-scoped entries."
        badge={
          <Badge className="bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-200">
            {total} record(s)
          </Badge>
        }
        actions={
          <Button variant="secondary" size="sm" onClick={() => load().catch((e) => setError(String(e.message || e)))}>
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </Button>
        }
      />

      {error && <AlertBanner tone="error" message={error} />}

      <FigmaReferenceDocsSection projectId={project?.id} />

      <SectionCard bodyClassName="p-4">
        <div className="flex flex-wrap gap-2.5 items-center">
          <div className="relative flex-1 min-w-[240px] max-w-md">
            <Search className="h-4 w-4 text-muted absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
            <Input
              className="pl-9"
              placeholder="Search title, body, category, source…"
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
          </div>
          <select
            className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
            value={scope}
            onChange={(e) => setScope(e.target.value)}
            aria-label="Scope filter"
          >
            <option value="">All visible scopes</option>
            <option value="global">Global only</option>
            <option value="project">This project only</option>
          </select>
        </div>
      </SectionCard>

      <div className="grid gap-4 lg:grid-cols-12">
        <SectionCard className="lg:col-span-5" title={`Records (${items.length})`} bodyClassName="p-0">
          {items.length === 0 ? (
            <div className="p-6">
              <EmptyState
                icon={<BookOpen className="h-7 w-7" />}
                title="No matching knowledge records"
                description="Try clearing your search or changing the scope filter."
              />
            </div>
          ) : (
            <ul className="max-h-[34rem] overflow-y-auto divide-y divide-border/70">
              {items.map((row) => (
                <li key={row.id}>
                  <button
                    type="button"
                    className={cn(
                      'w-full text-left px-4 py-3 hover:bg-slate-50/70 dark:hover:bg-slate-900/40 transition',
                      selected?.id === row.id && 'bg-blue-50/60 dark:bg-blue-950/30 border-l-2 border-l-accent',
                    )}
                    onClick={() => setSelected(row)}
                  >
                    <div className="font-semibold text-sm text-navy-950 dark:text-white line-clamp-1">{row.title}</div>
                    <div className="flex flex-wrap items-center gap-1.5 mt-1.5">
                      <Badge className="text-[10px] bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-200">
                        {row.scope}
                      </Badge>
                      <Badge className="text-[10px] bg-blue-50 text-blue-700 dark:bg-blue-950/50 dark:text-blue-200">
                        {row.approval_status}
                      </Badge>
                      <span className="text-[11px] text-muted line-clamp-1">{row.category}</span>
                    </div>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </SectionCard>

        <SectionCard
          className="lg:col-span-7"
          title={selected ? selected.title : 'Record Details'}
          subtitle={
            selected
              ? `Source: ${selected.source} · v${selected.version}${selected.evidence_ref ? ` · Evidence: ${selected.evidence_ref}` : ''}`
              : 'Select a knowledge record from the left list'
          }
        >
          {selected ? (
            <article className="space-y-4">
              {selected.summary && (
                <p className="text-sm text-muted border-l-2 border-accent pl-3 leading-relaxed">{selected.summary}</p>
              )}
              <pre className="whitespace-pre-wrap text-sm leading-relaxed font-sans bg-slate-50/80 dark:bg-slate-900/50 border border-border/70 rounded-xl p-4 max-h-[26rem] overflow-y-auto">
                {selected.body}
              </pre>
              <div className="text-xs text-muted">
                Last updated {new Date(selected.updated_at).toLocaleString()}
              </div>
            </article>
          ) : (
            <EmptyState
              icon={<BookOpen className="h-8 w-8" />}
              title="No record selected"
              description="Choose an entry on the left to inspect its documentation and evidence."
            />
          )}
        </SectionCard>
      </div>
    </div>
  )
}
