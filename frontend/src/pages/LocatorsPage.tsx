import { useEffect, useState } from 'react'
import { api, withProject, type LocatorCoverage } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { statusBadge } from '@/lib/utils'
import { useProject } from '@/lib/project'

const STATUS_LABELS: Record<string, string> = {
  figma_extracted: 'Figma Extracted',
  verified: 'Runtime Verified',
  unverified: 'Unverified',
  missing: 'Missing',
  duplicate: 'Duplicate',
  stale: 'Stale',
  imported: 'Imported (unverified)',
  discovered: 'Discovered (unverified)',
  invalid: 'Invalid',
}
const MANUAL_STATUSES = ['figma_extracted', 'unverified', 'missing', 'duplicate', 'stale', 'imported', 'invalid']
const statusLabel = (s: string) => STATUS_LABELS[s] || s

export function LocatorsPage() {
  const { project } = useProject()
  const [items, setItems] = useState<any[]>([])
  const [total, setTotal] = useState(0)
  const [coverage, setCoverage] = useState<LocatorCoverage | null>(null)
  const [platform, setPlatform] = useState('android')
  const [q, setQ] = useState('')
  const [status, setStatus] = useState('')
  const [message, setMessage] = useState<string | null>(null)
  const [hierarchy, setHierarchy] = useState<any>(null)
  const [editing, setEditing] = useState<any | null>(null)
  const [importText, setImportText] = useState('')
  const [form, setForm] = useState({ case_id: '', element_key: '', strategy: 'ACCESSIBILITY_ID', value: '', platform: 'android' })
  const [appPackage, setAppPackage] = useState(project?.app_package || 'com.caglobal.hp.sprocket')

  const load = async () => {
    if (!project?.id) return
    const data = await api.locators({ platform, q, status, page_size: 200 })
    setItems(data.items)
    setTotal(data.total)
    setCoverage(data.coverage ?? null)
  }

  useEffect(() => {
    // Wait until project scope is applied (setScopedProject) so the first fetch is not unscoped.
    if (!project?.id) return
    load().catch((e) => setMessage(String(e.message || e)))
  }, [project?.id, platform, q, status])

  const capture = async () => {
    setMessage(null)
    try {
      const result = (await api.captureHierarchy({ platform, app_package: appPackage })) as any
      setHierarchy(result)
      setMessage(`Captured hierarchy from ${result.udid}`)
    } catch (e: any) {
      setMessage(String(e.message || e))
    }
  }

  const verify = async (id: number) => {
    try {
      const result = (await api.verifyLocator({ locator_id: id, platform, app_package: appPackage })) as any
      setMessage(`Locator ${id}: ${result.status}`)
      await load()
    } catch (e: any) {
      setMessage(String(e.message || e))
    }
  }

  const create = async () => {
    try {
      await api.createLocator(form)
      setMessage('Locator saved')
      setForm({ case_id: '', element_key: '', strategy: 'ACCESSIBILITY_ID', value: '', platform })
      await load()
    } catch (e: any) {
      setMessage(String(e.message || e))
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
    try {
      const body: any = { strategy: editing.strategy, value: editing.value, screen_id: editing.screen_id === '' ? null : Number(editing.screen_id) }
      if (editing.verification_status !== 'verified') body.verification_status = editing.verification_status
      await api.updateLocator(editing.id, body)
      setMessage(`Locator ${editing.id} updated`)
      setEditing(null)
      await load()
    } catch (e: any) {
      setMessage(String(e.message || e))
    }
  }

  const runImport = async () => {
    try {
      const parsed = JSON.parse(importText)
      const rows = Array.isArray(parsed) ? parsed : [parsed]
      const result = await api.importLocators(rows.map((r: any) => ({ platform, ...r })))
      setMessage(
        `Import: ${result.inserted} inserted · ${result.skipped_existing.length} existing skipped` +
          (result.errors.length ? ` · errors: ${result.errors.join('; ')}` : ''),
      )
      setImportText('')
      await load()
    } catch (e: any) {
      setMessage(`Import failed: ${String(e.message || e)}`)
    }
  }

  const summaryCards = coverage
    ? [
        { label: 'Total locators', value: coverage.total },
        { label: 'Verified', value: coverage.verified },
        { label: 'Discovered', value: coverage.discovered },
        { label: 'Imported', value: coverage.imported },
        {
          label: 'Cases with locators',
          value: coverage.cases_with_locators,
          hint: `${coverage.cases_with_locators}/${coverage.total_cases} suite cases mapped`,
        },
        {
          label: 'Pages / screens',
          value: coverage.total_pages,
          hint: `${coverage.screens_covered} with locators · ${coverage.cache_screens} discovered · ${coverage.suite_screens} suite names`,
        },
      ]
    : [
        { label: 'Total locators', value: total },
        { label: 'Verified', value: '—' },
        { label: 'Discovered', value: '—' },
        { label: 'Imported', value: '—' },
        { label: 'Cases with locators', value: '—' },
        { label: 'Pages / screens', value: '—' },
      ]

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap justify-between gap-3">
        <div>
          <h1 className="font-display text-xl font-bold">Locator Repository</h1>
          <p className="text-sm text-muted">
            {coverage?.total ?? total} locators in <span className="font-semibold">{project?.name}</span>
            {coverage ? (
              <>
                {' '}
                · {coverage.total_pages} pages/screens · {coverage.cases_with_locators}/{coverage.total_cases} cases mapped
              </>
            ) : (
              <> · Android/iOS stored separately · never fabricated at runtime</>
            )}
          </p>
        </div>
        <div className="flex gap-2 items-center">
          <Input className="w-56" value={appPackage} onChange={(e) => setAppPackage(e.target.value)} placeholder="app package / bundle" />
          <Button onClick={capture}>Capture Device Hierarchy</Button>
        </div>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        {summaryCards.map((card) => (
          <div key={card.label} className="rounded-xl border border-border bg-surface p-4">
            <div className="text-xs uppercase tracking-wide text-muted">{card.label}</div>
            <div className="mt-2 font-display text-2xl font-bold text-navy-900 dark:text-white">{card.value}</div>
            {'hint' in card && card.hint ? <div className="mt-1 text-[11px] leading-snug text-muted">{card.hint}</div> : null}
          </div>
        ))}
      </div>

      {message && <div className="rounded-lg border border-border bg-surface px-4 py-3 text-sm">{message}</div>}

      <div className="grid md:grid-cols-4 gap-3">
        <Input placeholder="Search…" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className="h-10 rounded-md border border-border bg-surface px-3 text-sm" value={platform} onChange={(e) => setPlatform(e.target.value)}>
          <option value="android">Android</option>
          <option value="ios">iOS</option>
        </select>
        <select className="h-10 rounded-md border border-border bg-surface px-3 text-sm" value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">All statuses</option>
          {['figma_extracted', 'verified', 'unverified', 'missing', 'duplicate', 'stale', 'imported', 'discovered', 'invalid'].map((s) => <option key={s} value={s}>{statusLabel(s)}</option>)}
        </select>
        <a className="self-center text-sm text-accent underline" href={withProject('/api/reports/locators/download')}>Download locator report (CSV)</a>
      </div>

      {coverage?.by_status && (
        <div className="flex flex-wrap gap-2 text-xs">
          {Object.entries(coverage.by_status).map(([s, n]) => (
            <button key={s} type="button" className="rounded border border-border px-2 py-1 hover:bg-accent/10" onClick={() => setStatus(s)}>
              {statusLabel(s)}: <span className="tabular-nums font-semibold">{n}</span>
            </button>
          ))}
        </div>
      )}

      <div className="rounded-xl border border-border bg-surface p-4 space-y-2">
        <div className="text-sm font-semibold">Import locators (JSON)</div>
        <div className="text-xs text-muted">
          Array of {'{case_id, element_key, strategy, value, screen_id?, verification_status?}'} · additive only; existing rows skipped; Runtime Verified cannot be imported.
        </div>
        <textarea
          className="w-full h-24 font-mono text-xs rounded-lg border border-border bg-slate-50 dark:bg-slate-950 p-2"
          value={importText}
          onChange={(e) => setImportText(e.target.value)}
          placeholder='[{"case_id":"SENSE-UI-0003","element_key":"tid_continue","strategy":"ACCESSIBILITY_ID","value":"tid_continue"}]'
        />
        <Button size="sm" disabled={!importText.trim()} onClick={runImport}>Import</Button>
      </div>

      <div className="rounded-xl border border-border bg-surface p-4 grid md:grid-cols-5 gap-2">
        <Input placeholder="Case ID" value={form.case_id} onChange={(e) => setForm({ ...form, case_id: e.target.value })} />
        <Input placeholder="Element key" value={form.element_key} onChange={(e) => setForm({ ...form, element_key: e.target.value })} />
        <select className="h-10 rounded-md border border-border bg-surface px-3 text-sm" value={form.strategy} onChange={(e) => setForm({ ...form, strategy: e.target.value })}>
          {['ACCESSIBILITY_ID', 'XPATH', 'ID', 'CLASS_NAME', 'ANDROID_UIAUTOMATOR', 'IOS_PREDICATE', 'IOS_CLASS_CHAIN'].map((s) => <option key={s}>{s}</option>)}
        </select>
        <Input placeholder="Locator value" value={form.value} onChange={(e) => setForm({ ...form, value: e.target.value })} />
        <Button onClick={create}>Map Locator</Button>
      </div>

      <div className="rounded-xl border border-border bg-surface overflow-auto">
        <table className="w-full text-sm">
          <thead className="bg-slate-50 dark:bg-slate-900/50">
            <tr className="text-left text-muted border-b border-border">
              <th className="p-3">Case</th>
              <th>Element</th>
              <th>Platform</th>
              <th>Strategy</th>
              <th>Value</th>
              <th>Screen</th>
              <th>Status</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {items.map((row) =>
              editing?.id === row.id ? (
                <tr key={row.id} className="border-b border-border/70 bg-accent/5">
                  <td className="p-3 font-medium">{row.case_id}</td>
                  <td>{row.element_key}</td>
                  <td>{row.platform}</td>
                  <td>
                    <select className="h-8 rounded border border-border bg-surface px-1 text-xs" value={editing.strategy} onChange={(e) => setEditing({ ...editing, strategy: e.target.value })}>
                      {['ACCESSIBILITY_ID', 'XPATH', 'ID', 'CLASS_NAME', 'ANDROID_UIAUTOMATOR', 'IOS_PREDICATE', 'IOS_CLASS_CHAIN'].map((s) => <option key={s}>{s}</option>)}
                    </select>
                  </td>
                  <td><Input className="h-8 text-xs font-mono" value={editing.value} onChange={(e) => setEditing({ ...editing, value: e.target.value })} /></td>
                  <td><Input className="h-8 w-20 text-xs" placeholder="screen id" value={editing.screen_id} onChange={(e) => setEditing({ ...editing, screen_id: e.target.value })} /></td>
                  <td>
                    {editing.verification_status === 'verified' ? (
                      <Badge className={statusBadge('verified')}>{statusLabel('verified')}</Badge>
                    ) : (
                      <select className="h-8 rounded border border-border bg-surface px-1 text-xs" value={editing.verification_status} onChange={(e) => setEditing({ ...editing, verification_status: e.target.value })}>
                        {[...new Set([editing.verification_status, ...MANUAL_STATUSES])].map((s) => <option key={s} value={s}>{statusLabel(s)}</option>)}
                      </select>
                    )}
                  </td>
                  <td className="p-3 flex gap-1">
                    <Button size="sm" onClick={saveEdit}>Save</Button>
                    <Button size="sm" variant="secondary" onClick={() => setEditing(null)}>Cancel</Button>
                  </td>
                </tr>
              ) : (
                <tr key={row.id} className="border-b border-border/70">
                  <td className="p-3 font-medium">{row.case_id}</td>
                  <td>{row.element_key}</td>
                  <td>{row.platform}</td>
                  <td>{row.strategy}</td>
                  <td className="max-w-sm truncate font-mono text-xs">{row.value}</td>
                  <td className="text-xs tabular-nums">{row.screen_id ?? '—'}</td>
                  <td><Badge className={statusBadge(row.verification_status)}>{statusLabel(row.verification_status)}</Badge></td>
                  <td className="p-3 flex gap-1">
                    <Button size="sm" variant="secondary" onClick={() => startEdit(row)}>Edit</Button>
                    <Button size="sm" variant="secondary" onClick={() => verify(row.id)} title="Requires a connected device (runtime)">Verify (device)</Button>
                  </td>
                </tr>
              ),
            )}
          </tbody>
        </table>
      </div>

      {hierarchy && (
        <div className="rounded-xl border border-border bg-surface p-4 space-y-2">
          <div className="font-semibold">Latest hierarchy capture</div>
          <div className="text-xs text-muted">{hierarchy.page_source_path} · {hierarchy.screenshot_path}</div>
          <pre className="text-xs overflow-auto max-h-80 bg-slate-50 dark:bg-slate-950 p-3 rounded-lg">{hierarchy.page_source_preview}</pre>
        </div>
      )}
    </div>
  )
}
