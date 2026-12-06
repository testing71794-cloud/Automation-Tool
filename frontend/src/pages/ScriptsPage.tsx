import { useEffect, useState } from 'react'
import { api, withProject } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { statusBadge } from '@/lib/utils'
import { selectedCasesKey, useProject } from '@/lib/project'

export function ScriptsPage() {
  const { project } = useProject()
  const [scripts, setScripts] = useState<any[]>([])
  const [selected, setSelected] = useState<any | null>(null)
  const [content, setContent] = useState('')
  const [caseIds, setCaseIds] = useState('SENSE-UI-0003,SENSE-UI-0004,SENSE-UI-0005,SENSE-UI-0006')
  const [module, setModule] = useState('02 Onboarding')
  const [message, setMessage] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [validation, setValidation] = useState<any | null>(null)

  const load = async () => {
    const rows = await api.scripts({ platform: 'android' })
    setScripts(rows)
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
    load().catch((e) => setMessage(String(e.message || e)))
  }, [])

  const generate = async (mode: 'selected' | 'module' | 'bulk' | 'invalid') => {
    setBusy(true)
    setMessage(null)
    try {
      const body: any = { platform: 'android' }
      if (mode === 'selected') body.case_ids = caseIds.split(',').map((s) => s.trim()).filter(Boolean)
      if (mode === 'module') body.module = module
      if (mode === 'bulk') body.bulk_all = true
      if (mode === 'invalid') {
        const invalidIds = scripts.filter((s) => !s.syntax_valid).map((s) => s.case_id)
        if (!invalidIds.length) {
          setMessage('No invalid scripts to regenerate.')
          return
        }
        body.case_ids = invalidIds
      }
      const rows = await api.generateScripts(body)
      setMessage(`Generated ${rows.length} scripts (${rows.filter((r) => r.syntax_valid).length} syntax-valid)`)
      await load()
      if (rows[0]) {
        setSelected(rows[0])
        setContent(rows[0].content || '')
      }
    } catch (e: any) {
      setMessage(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  const validateAll = async () => {
    setBusy(true)
    try {
      const report = await api.scriptValidation({ platform: 'android' })
      setValidation(report)
      const counts = Object.entries(report.by_readiness || {})
        .map(([k, v]) => `${k} ${v}`)
        .join(' · ')
      setMessage(`Static validation of ${report.total} script(s) · ${counts} · ${report.with_issues} with issues (no device run)`)
      await load()
    } catch (e: any) {
      setMessage(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  const validateSelected = async () => {
    if (!selected) {
      setMessage('Select a script to view validation issues.')
      return
    }
    try {
      const report = await api.scriptValidation({ ids: [selected.id] })
      const item = report.items?.[0]
      setValidation(report)
      setMessage(
        item?.issues?.length
          ? `${selected.case_id} · ${item.readiness_status} · issues: ${item.issues.join('; ')}`
          : `${selected.case_id} · Validation OK — ${item?.readiness_status ?? selected.readiness_status}`,
      )
    } catch (e: any) {
      setMessage(String(e.message || e))
    }
  }

  const viewScript = (s: any) => {
    setSelected(s)
    setContent(s.content || '')
  }

  const issuesById = new Map<number, string[]>((validation?.items || []).map((i: any) => [i.script_id, i.issues]))

  const save = async () => {
    if (!selected) return
    const updated = (await api.updateScript(selected.id, content)) as any
    setSelected(updated)
    setMessage(updated.syntax_valid ? 'Saved — syntax OK' : `Saved — ${updated.syntax_message}`)
    await load()
  }

  return (
    <div className="space-y-4">
      <div>
        <h1 className="font-display text-xl font-bold">Script Generation</h1>
        <p className="text-sm text-muted">
          Scripts for <span className="font-semibold">{project?.name}</span> · deterministic Appium Python scripts with reusable helpers. No fabricated locators.
        </p>
      </div>

      {message && <div className="rounded-lg border border-border bg-surface px-4 py-3 text-sm">{message}</div>}

      <div className="rounded-xl border border-border bg-surface p-4 grid lg:grid-cols-3 gap-3">
        <div className="space-y-2">
          <label className="text-xs text-muted">Case IDs</label>
          <Input value={caseIds} onChange={(e) => setCaseIds(e.target.value)} />
          <div className="flex flex-wrap gap-2">
            <Button disabled={busy} onClick={() => generate('selected')}>Generate Selected</Button>
            <Button variant="secondary" disabled={busy} onClick={validateAll}>Validate</Button>
            <Button variant="secondary" disabled={busy} onClick={() => generate('invalid')}>Regenerate Invalid</Button>
          </div>
        </div>
        <div className="space-y-2">
          <label className="text-xs text-muted">Module</label>
          <Input value={module} onChange={(e) => setModule(e.target.value)} />
          <Button variant="secondary" disabled={busy} onClick={() => generate('module')}>Generate Module</Button>
        </div>
        <div className="space-y-2">
          <label className="text-xs text-muted">Bulk</label>
          <div className="text-sm text-muted">Generate for every case in {project?.name}</div>
          <Button variant="secondary" disabled={busy} onClick={() => generate('bulk')}>Generate All</Button>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-3 text-xs text-muted">
        <span>
          Statuses: Draft (unverified locators) · Blocked (syntax or no locator) · Ready for Execution (syntax + verified/imported locators) ·
          Runtime Verified (only from a passed device run in SQLite)
        </span>
        <a className="text-accent underline" href={withProject('/api/scripts/export/zip?platform=android')}>Download all (ZIP)</a>
        <a className="text-accent underline" href={withProject('/api/reports/scripts/download?platform=android')}>Validation report (CSV)</a>
      </div>

      <div className="grid lg:grid-cols-2 gap-4">
        <div className="rounded-xl border border-border bg-surface overflow-auto max-h-[70vh]">
          <table className="w-full text-sm">
            <thead className="sticky top-0 bg-slate-50 dark:bg-slate-900/60">
              <tr className="text-left text-muted border-b border-border">
                <th className="p-3">Case</th>
                <th>Kind</th>
                <th>Syntax</th>
                <th>Readiness</th>
                <th>Issues</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {scripts.map((s) => (
                <tr
                  key={s.id}
                  className="border-b border-border/70 cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-900/40"
                  onClick={() => viewScript(s)}
                >
                  <td className="p-3 font-medium">{s.case_id}</td>
                  <td>{s.script_kind}</td>
                  <td><Badge className={statusBadge(s.syntax_valid ? 'passed' : 'failed')}>{s.syntax_valid ? 'valid' : 'invalid'}</Badge></td>
                  <td><Badge className={statusBadge(s.readiness_status === 'Ready for Execution' || s.readiness_status === 'Runtime Verified' ? 'passed' : 'blocked')}>{s.readiness_status || 'Draft'}</Badge></td>
                  <td className="text-xs text-muted tabular-nums">{issuesById.has(s.id) ? issuesById.get(s.id)!.length : '—'}</td>
                  <td className="pr-2">
                    <Button size="sm" variant="secondary" onClick={(e) => { e.stopPropagation(); viewScript(s) }}>View Script</Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="rounded-xl border border-border bg-surface p-4 space-y-3">
          <div className="flex justify-between items-center">
            <div className="font-semibold">{selected ? selected.case_id : 'Script preview'}</div>
            <div className="flex gap-2">
              {selected && (
                <a className="text-sm text-accent underline" href={withProject(`/api/scripts/${selected.id}/download`)}>Download .py</a>
              )}
              <Button size="sm" variant="secondary" disabled={!selected} onClick={validateSelected}>View Validation Issues</Button>
              <Button size="sm" disabled={!selected} onClick={save}>Save edits</Button>
            </div>
          </div>
          <textarea
            className="w-full h-[58vh] font-mono text-xs rounded-lg border border-border bg-slate-50 dark:bg-slate-950 p-3"
            value={content}
            onChange={(e) => setContent(e.target.value)}
            placeholder="Select or generate a script to preview"
          />
        </div>
      </div>
    </div>
  )
}
