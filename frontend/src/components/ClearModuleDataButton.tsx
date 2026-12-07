import { useEffect, useState } from 'react'
import { Loader2, Trash2, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { AlertBanner } from '@/components/ui/card'
import {
  api,
  type ClearDataModule,
  type ClearModuleDataPreview,
  type ClearModuleDataResult,
} from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { useProject } from '@/lib/project'

const CLEAR_ROLES = new Set(['administrator', 'qa_lead'])

const MODULE_LABELS: Record<ClearDataModule, string> = {
  figma_flow: 'Figma & Flow jobs',
  test_cases: 'Test cases',
  locators: 'Locator verification data',
  scripts: 'Generated scripts',
  automation_execution: 'Automation execution',
  reports: 'Report run data',
  dfd: 'DFD & navigation records',
  dashboard: 'Dashboard cache',
  all_non_figma: 'All non-Figma project data',
}

export function ClearModuleDataButton({
  module,
  alternatives = [],
}: {
  module: ClearDataModule
  alternatives?: ClearDataModule[]
}) {
  const { session } = useAuth()
  const { project } = useProject()
  const [open, setOpen] = useState(false)
  const [selected, setSelected] = useState<ClearDataModule>(module)
  const [preview, setPreview] = useState<ClearModuleDataPreview | null>(null)
  const [confirmText, setConfirmText] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<ClearModuleDataResult | null>(null)

  useEffect(() => {
    if (!open || !project) return
    setPreview(null)
    setError(null)
    api
      .previewClearModuleData(project.id, selected)
      .then(setPreview)
      .catch((e: Error) => setError(e.message))
  }, [open, project, selected])

  if (!project || !CLEAR_ROLES.has(session?.role_slug ?? '')) return null

  const options = [module, ...alternatives]

  const close = () => {
    setOpen(false)
    setConfirmText('')
    setError(null)
    if (result) window.location.reload()
  }

  const submit = async () => {
    setLoading(true)
    setError(null)
    try {
      setResult(await api.clearModuleData(project.id, selected))
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }

  const rows = Object.entries(preview?.counts ?? {})

  return (
    <>
      <Button variant="secondary" size="sm" onClick={() => { setResult(null); setSelected(module); setOpen(true) }}>
        <Trash2 className="h-3.5 w-3.5" />
        Clear data
      </Button>
      {open && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-modal="true">
          <div className="w-full max-w-lg rounded-xl border border-border bg-surface p-5 shadow-lg space-y-4">
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2 className="font-display text-lg font-semibold text-navy-950 dark:text-white">Clear data</h2>
                <p className="text-xs text-muted">
                  Project <span className="font-semibold">{project.name}</span> only. Figma screens, elements, locators
                  and navigation are always kept.
                </p>
              </div>
              <Button variant="ghost" size="icon" onClick={close} aria-label="Close">
                <X className="h-4 w-4" />
              </Button>
            </div>

            {result ? (
              <div className="space-y-3">
                <AlertBanner tone="success" message={`Deleted ${result.total_deleted} row(s) from ${MODULE_LABELS[result.module]}.`} />
                <table className="w-full text-sm">
                  <tbody>
                    {Object.entries({ ...result.deleted, ...result.updated }).map(([table, n]) => (
                      <tr key={table} className="border-b border-border/60">
                        <td className="py-1 font-mono text-xs">{table}</td>
                        <td className="py-1 text-right tabular-nums">{n}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <div className="flex justify-end">
                  <Button onClick={close}>Close &amp; refresh</Button>
                </div>
              </div>
            ) : (
              <div className="space-y-3">
                {options.length > 1 && (
                  <div className="flex flex-wrap gap-3 text-sm">
                    {options.map((m) => (
                      <label key={m} className="inline-flex items-center gap-1.5">
                        <input type="radio" checked={selected === m} onChange={() => setSelected(m)} />
                        {MODULE_LABELS[m]}
                      </label>
                    ))}
                  </div>
                )}
                {preview ? (
                  <>
                    <p className="text-sm">{preview.description}</p>
                    {rows.length > 0 && (
                      <table className="w-full text-sm">
                        <tbody>
                          {rows.map(([table, n]) => (
                            <tr key={table} className="border-b border-border/60">
                              <td className="py-1 font-mono text-xs">{table}</td>
                              <td className="py-1 text-right tabular-nums">{n}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    )}
                    {preview.active_job && (
                      <AlertBanner
                        tone="warning"
                        message={`A job is running (${preview.active_job.table} ${preview.active_job.job_id}). Clearing is blocked until it finishes.`}
                      />
                    )}
                  </>
                ) : (
                  !error && (
                    <div className="flex items-center gap-2 text-sm text-muted">
                      <Loader2 className="h-4 w-4 animate-spin" /> Loading what will be deleted…
                    </div>
                  )
                )}
                {error && <AlertBanner tone="error" message={error} />}
                <label className="block text-sm space-y-1">
                  <span>
                    Type <span className="font-mono font-semibold">CLEAR</span> to confirm
                  </span>
                  <Input value={confirmText} onChange={(e) => setConfirmText(e.target.value)} placeholder="CLEAR" />
                </label>
                <div className="flex justify-end gap-2">
                  <Button variant="secondary" onClick={close} disabled={loading}>
                    Cancel
                  </Button>
                  <Button
                    variant="danger"
                    onClick={submit}
                    disabled={loading || confirmText !== 'CLEAR' || !preview || !!preview.active_job}
                  >
                    {loading ? <Loader2 className="h-4 w-4 animate-spin" /> : <Trash2 className="h-4 w-4" />}
                    Clear {MODULE_LABELS[selected]}
                  </Button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </>
  )
}
