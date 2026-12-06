import { useEffect, useState } from 'react'
import { api, type LocatorCoverage } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { statusBadge } from '@/lib/utils'
import { useProject } from '@/lib/project'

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
    await api.createLocator(form)
    setMessage('Locator saved')
    setForm({ case_id: '', element_key: '', strategy: 'ACCESSIBILITY_ID', value: '', platform })
    await load()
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
          {['figma_extracted', 'imported', 'unverified', 'verified', 'discovered', 'invalid', 'missing', 'duplicate', 'stale'].map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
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
              <th>Status</th>
              <th></th>
            </tr>
          </thead>
          <tbody>
            {items.map((row) => (
              <tr key={row.id} className="border-b border-border/70">
                <td className="p-3 font-medium">{row.case_id}</td>
                <td>{row.element_key}</td>
                <td>{row.platform}</td>
                <td>{row.strategy}</td>
                <td className="max-w-sm truncate font-mono text-xs">{row.value}</td>
                <td><Badge className={statusBadge(row.verification_status)}>{row.verification_status}</Badge></td>
                <td className="p-3"><Button size="sm" variant="secondary" onClick={() => verify(row.id)}>Verify</Button></td>
              </tr>
            ))}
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
