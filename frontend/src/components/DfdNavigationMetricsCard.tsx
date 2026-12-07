import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api } from '@/lib/api'
import { Badge } from '@/components/ui/badge'
import { SectionCard } from '@/components/ui/card'

type Metric = { value: number | null; label: string; link?: string }

const ORDER = [
  'figma_navigation',
  'dfd_navigation',
  'resolved_navigation',
  'conflicting_navigation',
  'questions_auto_resolved',
  'questions_resolved_via_kb',
  'ai_suggestions_pending',
  'manual_qa_required',
  'revalidation_required',
  'navigation_coverage',
  'cases_complete_paths',
  'automation_readiness',
]

export function DfdNavigationMetricsCard({ projectId }: { projectId?: number | null }) {
  const navigate = useNavigate()
  const [data, setData] = useState<any | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!projectId) return
    api.dfdMetrics().then(setData).catch((e) => setError(String(e.message || e)))
  }, [projectId])

  if (error) return null
  if (!data) return null
  const metrics: Record<string, Metric> = data.metrics || {}
  const dfd = data.dfd || {}
  return (
    <SectionCard
      title="DFD & Navigation Resolution"
      subtitle={`SQLite-derived · zero AI tokens · ${dfd.approved_version_no ? `approved DFD v${dfd.approved_version_no}` : 'no approved DFD'}`}
      actions={
        <Badge className="bg-slate-50 text-slate-700 border-slate-200">
          DFD: {dfd.status || 'not_uploaded'}
          {dfd.current_version_no ? ` · v${dfd.current_version_no}` : ''}
        </Badge>
      }
    >
      <div className="grid grid-cols-2 md:grid-cols-4 xl:grid-cols-6 gap-2.5">
        {ORDER.filter((k) => metrics[k]).map((k) => {
          const m = metrics[k] as Metric & Record<string, any>
          const display = k === 'navigation_coverage' ? `${m.value ?? 0}%` : m.value ?? '—'
          const hint =
            k === 'navigation_coverage'
              ? `${m.reachable}/${m.total} screens reachable`
              : k === 'cases_complete_paths'
                ? `of ${m.total} cases · ${m.blocked} blocked by QA`
                : k === 'automation_readiness'
                  ? `of ${m.scripts_total} scripts · ${m.approved_cases} approved cases`
                  : k === 'conflicting_navigation'
                    ? `${m.open_questions} open conflict question(s)`
                    : undefined
          return (
            <button
              key={k}
              type="button"
              onClick={() => m.link && navigate(m.link)}
              disabled={!m.link}
              className="text-left rounded-lg border border-border px-3 py-2.5 hover:border-accent/60 hover:bg-slate-50/70 dark:hover:bg-slate-900/40 disabled:cursor-default"
            >
              <div className="text-[10px] font-semibold uppercase tracking-wide text-muted">{m.label}</div>
              <div className="font-display text-xl font-bold tabular-nums text-navy-950 dark:text-white">{display}</div>
              {hint && <div className="text-[10px] text-muted leading-snug">{hint}</div>}
            </button>
          )
        })}
      </div>
    </SectionCard>
  )
}
