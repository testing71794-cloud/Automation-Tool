import { useEffect, useState } from 'react'
import { api, type KnowledgeRecord } from '@/lib/api'
import { useProject } from '@/lib/project'
import { Input } from '@/components/ui/input'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { cn } from '@/lib/utils'

export function KnowledgeBasePage() {
  const { project } = useProject()
  const [items, setItems] = useState<KnowledgeRecord[]>([])
  const [total, setTotal] = useState(0)
  const [q, setQ] = useState('')
  const [scope, setScope] = useState('')
  const [selected, setSelected] = useState<KnowledgeRecord | null>(null)
  const [message, setMessage] = useState<string | null>(null)

  const load = async () => {
    if (!project?.id) return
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
    load().catch((e) => setMessage(String(e.message || e)))
  }, [project?.id, q, scope])

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="font-display text-2xl font-bold text-navy-900 dark:text-white">Knowledge Base</h1>
          <p className="text-sm text-muted">
            Curated app, DFD, and locator notes — global docs plus project-scoped entries.
          </p>
        </div>
        <Badge className="border-border">{total} records</Badge>
      </div>

      {message && <div className="text-sm text-fail">{message}</div>}

      <div className="flex flex-wrap gap-2 items-center">
        <Input
          placeholder="Search title, body, category, source…"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          className="max-w-md"
        />
        <select
          className="h-10 rounded-md border border-border bg-surface px-3 text-sm"
          value={scope}
          onChange={(e) => setScope(e.target.value)}
          aria-label="Scope filter"
        >
          <option value="">All visible</option>
          <option value="global">Global only</option>
          <option value="project">This project</option>
        </select>
        <Button variant="secondary" size="sm" onClick={() => load().catch((e) => setMessage(String(e.message || e)))}>
          Refresh
        </Button>
      </div>

      <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)]">
        <div className="rounded-xl border border-border bg-surface overflow-hidden">
          <div className="border-b border-border px-3 py-2 text-xs font-medium text-muted uppercase tracking-wide">
            Records
          </div>
          <ul className="max-h-[28rem] overflow-y-auto divide-y divide-border">
            {items.map((row) => (
              <li key={row.id}>
                <button
                  type="button"
                  className={cn(
                    'w-full text-left px-3 py-2.5 hover:bg-muted/40 transition-colors',
                    selected?.id === row.id && 'bg-accent/10',
                  )}
                  onClick={() => setSelected(row)}
                >
                  <div className="font-medium text-sm line-clamp-1">{row.title}</div>
                  <div className="flex flex-wrap gap-1.5 mt-1">
                    <Badge className="text-[10px] bg-muted/50">
                      {row.scope}
                    </Badge>
                    <Badge className="text-[10px] border-border">
                      {row.approval_status}
                    </Badge>
                    <span className="text-[11px] text-muted line-clamp-1">{row.category}</span>
                  </div>
                </button>
              </li>
            ))}
            {!items.length && <li className="px-3 py-8 text-sm text-muted text-center">No records match.</li>}
          </ul>
        </div>

        <div className="rounded-xl border border-border bg-surface p-4 min-h-[16rem]">
          {selected ? (
            <RecordDetail row={selected} />
          ) : (
            <div className="text-muted text-sm">Select a record to view details.</div>
          )}
        </div>
      </div>
    </div>
  )
}

function RecordDetail({ row }: { row: KnowledgeRecord }) {
  return (
    <article className="space-y-3">
      <div>
        <h2 className="font-display text-xl font-bold">{row.title}</h2>
        <div className="flex flex-wrap gap-2 mt-2 text-xs text-muted">
          <span>Source: {row.source}</span>
          <span>v{row.version}</span>
          {row.evidence_ref && <span>Evidence: {row.evidence_ref}</span>}
        </div>
      </div>
      {row.summary && <p className="text-sm text-muted border-l-2 border-accent pl-3">{row.summary}</p>}
      <pre className="whitespace-pre-wrap text-sm leading-relaxed font-sans bg-muted/20 rounded-lg p-3 max-h-[22rem] overflow-y-auto">
        {row.body}
      </pre>
      <div className="text-xs text-muted">Updated {new Date(row.updated_at).toLocaleString()}</div>
    </article>
  )
}