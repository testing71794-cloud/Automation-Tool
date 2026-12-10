import { useEffect, useState } from 'react'
import { Loader2, RotateCcw, Trash2, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { AlertBanner } from '@/components/ui/card'
import { api, type ScreenRemovePreview } from '@/lib/api'
import { useAuth } from '@/lib/auth'

export type ScreenRemovalMode = 'remove' | 'restore' | 'delete'

const REMOVE_ROLES = new Set(['administrator', 'qa_lead', 'qa_engineer'])
const DELETE_ROLES = new Set(['administrator', 'qa_lead'])

export function useScreenRemovalAccess() {
  const { session } = useAuth()
  const role = session?.role_slug ?? ''
  return { canRemove: REMOVE_ROLES.has(role), canDelete: DELETE_ROLES.has(role) }
}

const TITLES: Record<ScreenRemovalMode, string> = {
  remove: 'Remove screens',
  restore: 'Restore screens',
  delete: 'Delete screens permanently',
}

export function ScreenRemovalDialog({
  projectId,
  projectName,
  screenIds,
  mode,
  onClose,
}: {
  projectId: number
  projectName: string
  screenIds: number[]
  mode: ScreenRemovalMode
  onClose: (changed: boolean) => void
}) {
  const [preview, setPreview] = useState<ScreenRemovePreview | null>(null)
  const [reason, setReason] = useState('')
  const [confirmText, setConfirmText] = useState('')
  const [includeDrafts, setIncludeDrafts] = useState(false)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState<string | null>(null)

  useEffect(() => {
    setPreview(null)
    setError(null)
    api
      .screenRemovePreview(projectId, screenIds)
      .then(setPreview)
      .catch((e: Error) => setError(e.message))
  }, [projectId, screenIds])

  const submit = async () => {
    setLoading(true)
    setError(null)
    try {
      if (mode === 'remove') {
        const r = await api.removeScreens(projectId, screenIds, reason.trim())
        setDone(`Removed ${r.removed} screen(s)${r.already_removed ? ` · ${r.already_removed} already removed` : ''}.`)
      } else if (mode === 'restore') {
        const r = await api.restoreScreens(projectId, screenIds)
        setDone(`Restored ${r.restored} screen(s)${r.not_removed ? ` · ${r.not_removed} were not removed` : ''}.`)
      } else {
        const r = await api.deleteScreensPermanently(projectId, screenIds, includeDrafts)
        const d = r.deleted
        setDone(
          `Permanently deleted ${r.deleted_screens} screen(s), ${d.elements ?? 0} element(s), ${d.locators ?? 0} locator(s), ` +
            `${d.nav_flows ?? 0} nav edge(s), ${d.dfd_screen_mappings ?? 0} DFD mapping(s)` +
            (r.deleted_draft_cases.length ? `, ${r.deleted_draft_cases.length} draft case(s)` : '') +
            '.',
        )
      }
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }

  const p = preview
  const blockedByApproved = mode === 'delete' && !!p && p.approved_test_cases.length > 0
  const needsDraftOption = mode === 'delete' && !!p && p.draft_test_cases.length > 0 && !includeDrafts
  const canSubmit =
    !!p &&
    !p.active_job &&
    !loading &&
    (mode !== 'delete' || (confirmText === 'DELETE' && p.can_delete_permanently && !blockedByApproved && !needsDraftOption))

  const rows: [string, number | string][] = p
    ? [
        ['Elements', p.element_count],
        ['Locators', p.locator_count],
        ['Navigation edges out / in', `${p.nav_edges_out} / ${p.nav_edges_in}`],
        ['Test cases referencing', `${p.test_case_count} (${p.approved_test_cases.length} approved)`],
        ['Open QA clarifications', p.open_qa_clarifications],
        ['DFD screen mappings', p.dfd_screen_mappings],
      ]
    : []

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-modal="true">
      <div className="w-full max-w-lg rounded-xl border border-border bg-surface p-5 shadow-lg space-y-4">
        <div className="flex items-start justify-between gap-3">
          <div>
            <h2 className="font-display text-lg font-semibold text-navy-950 dark:text-white">{TITLES[mode]}</h2>
            <p className="text-xs text-muted">
              Project <span className="font-semibold">{projectName}</span> · {screenIds.length} screen(s)
            </p>
          </div>
          <Button variant="ghost" size="icon" onClick={() => onClose(!!done)} aria-label="Close">
            <X className="h-4 w-4" />
          </Button>
        </div>

        {done ? (
          <div className="space-y-3">
            <AlertBanner tone="success" message={done} />
            <div className="flex justify-end">
              <Button onClick={() => onClose(true)}>Close &amp; refresh</Button>
            </div>
          </div>
        ) : (
          <div className="space-y-3">
            <p className="text-sm">
              {mode === 'remove' &&
                'Soft removal: the screens are hidden from lists, coverage, test/script generation, navigation and dashboard counts. Their elements, locators and nav edges are kept but inactive. Re-importing Figma will not bring them back; use Restore to reverse.'}
              {mode === 'restore' && 'Restore reactivates the screens and their elements, locators and nav edges.'}
              {mode === 'delete' &&
                'Permanently deletes the screens, their elements, locators, nav edges and DFD screen mappings. QA clarifications are kept (unlinked). Approved test cases are never deleted and block this action.'}
            </p>
            {p ? (
              <>
                <div className="max-h-28 overflow-auto rounded-md border border-border/60 px-2 py-1 text-xs">
                  {p.screens.map((s) => (
                    <div key={s.id} className="truncate">
                      <span className="font-medium">{s.name || s.screen_code}</span>{' '}
                      <span className="font-mono text-muted">{s.figma_node_id}</span>
                    </div>
                  ))}
                </div>
                <table className="w-full text-sm" aria-label="Removal impact">
                  <tbody>
                    {rows.map(([label, n]) => (
                      <tr key={label} className="border-b border-border/60">
                        <td className="py-1">{label}</td>
                        <td className="py-1 text-right tabular-nums">{n}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                {p.active_job && (
                  <AlertBanner
                    tone="warning"
                    message={`A job is running (${p.active_job.table} ${p.active_job.job_id}). This action is blocked until it finishes.`}
                  />
                )}
                {blockedByApproved && (
                  <AlertBanner
                    tone="error"
                    message={`Blocked: approved test cases reference these screens: ${p.approved_test_cases.join(', ')}`}
                  />
                )}
                {mode === 'delete' && !p.can_delete_permanently && (
                  <AlertBanner tone="error" message="Only administrators or the project QA lead can delete screens permanently." />
                )}
              </>
            ) : (
              !error && (
                <div className="flex items-center gap-2 text-sm text-muted">
                  <Loader2 className="h-4 w-4 animate-spin" /> Loading impact…
                </div>
              )
            )}
            {error && <AlertBanner tone="error" message={error} />}
            {mode === 'remove' && (
              <label className="block text-sm space-y-1">
                <span>Reason (optional)</span>
                <Input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. obsolete design" />
              </label>
            )}
            {mode === 'delete' && (
              <>
                {p && p.draft_test_cases.length > 0 && (
                  <label className="flex items-start gap-2 text-sm">
                    <input type="checkbox" checked={includeDrafts} onChange={(e) => setIncludeDrafts(e.target.checked)} />
                    <span>
                      Also delete {p.draft_test_cases.length} draft (unapproved) test case(s): {p.draft_test_cases.slice(0, 10).join(', ')}
                      {p.draft_test_cases.length > 10 ? '…' : ''}
                    </span>
                  </label>
                )}
                <label className="block text-sm space-y-1">
                  <span>
                    Type <span className="font-mono font-semibold">DELETE</span> to confirm
                  </span>
                  <Input value={confirmText} onChange={(e) => setConfirmText(e.target.value)} placeholder="DELETE" />
                </label>
              </>
            )}
            <div className="flex justify-end gap-2">
              <Button variant="secondary" onClick={() => onClose(false)} disabled={loading}>
                Cancel
              </Button>
              <Button variant={mode === 'restore' ? 'primary' : 'danger'} onClick={submit} disabled={!canSubmit}>
                {loading ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : mode === 'restore' ? (
                  <RotateCcw className="h-4 w-4" />
                ) : (
                  <Trash2 className="h-4 w-4" />
                )}
                {mode === 'remove' ? 'Remove' : mode === 'restore' ? 'Restore' : 'Delete permanently'}
              </Button>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
