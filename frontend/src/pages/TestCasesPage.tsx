import { useEffect, useMemo, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { api, type TestCase } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { statusBadge } from '@/lib/utils'
import { selectedCasesKey, useProject } from '@/lib/project'

export function TestCasesPage() {
  const { project, refresh: refreshProjects } = useProject()
  const [params, setParams] = useSearchParams()
  const [items, setItems] = useState<TestCase[]>([])
  const [modules, setModules] = useState<string[]>([])
  const [total, setTotal] = useState(0)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState(false)
  const [generating, setGenerating] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [detail, setDetail] = useState<TestCase | null>(null)

  const filters = useMemo(
    () => ({
      q: params.get('q') || '',
      module: params.get('module') || '',
      status: params.get('status') || '',
      has_script: params.get('has_script') || '',
      page: Number(params.get('page') || 1),
    }),
    [params],
  )

  const load = async () => {
    const data = await api.testCases({
      q: filters.q || undefined,
      module: filters.module || undefined,
      status: filters.status || undefined,
      has_script: filters.has_script === '' ? undefined : filters.has_script === 'true',
      page: filters.page,
      page_size: 50,
    })
    setItems(data.items)
    setModules(data.modules)
    setTotal(data.total)
  }

  useEffect(() => {
    load().catch((e) => setMessage(String(e.message || e)))
  }, [filters.q, filters.module, filters.status, filters.has_script, filters.page])

  const updateParam = (key: string, value: string) => {
    const next = new URLSearchParams(params)
    if (!value) next.delete(key)
    else next.set(key, value)
    if (key !== 'page') next.set('page', '1')
    setParams(next)
  }

  const onImport = async (file?: File | null) => {
    if (!file) return
    setBusy(true)
    setMessage(null)
    try {
      const result = await api.importSuite(file)
      setMessage(
        result.duplicate
          ? `${project?.name}: ${result.message}`
          : `Imported into ${project?.name}: TC ${result.test_cases_upserted}, checks ${result.element_checks_upserted}, locs ${result.locators_imported}`,
      )
      await load()
      await refreshProjects()
    } catch (e: any) {
      setMessage(String(e.message || e))
    } finally {
      setBusy(false)
    }
  }

  const onGeneratePreview = async () => {
    setGenerating(true)
    setMessage(null)
    try {
      const result = await api.generateTestCases({ dry_run: true, limit: 25 })
      const sample = result.candidates[0]
      setMessage(
        sample
          ? `${result.message} · preview sample ${sample.case_id}: ${sample.title} (${sample.target_screen})`
          : result.message,
      )
    } catch (e: any) {
      setMessage(String(e.message || e))
    } finally {
      setGenerating(false)
    }
  }

  const onGenerateApply = async () => {
    setGenerating(true)
    setMessage(null)
    try {
      const preview = await api.generateTestCases({ dry_run: true })
      const count = preview.candidate_count
      if (count === 0) {
        setMessage(preview.message || 'No new draft candidates to insert.')
        return
      }
      const capNote =
        count >= 500 ? ' (capped at 500 per run when limit omitted)' : ''
      const ok = window.confirm(
        `Insert ${count} additive draft test case(s) from Figma screens/elements/nav flows?${capNote} Existing cases are never overwritten.`,
      )
      if (!ok) {
        setMessage(`Cancelled — preview had ${count} candidate(s).`)
        return
      }
      const result = await api.generateTestCases({ dry_run: false })
      const sampleId = result.inserted_case_ids[0]
      setMessage(
        sampleId
          ? `${result.message} · sample ${sampleId}`
          : result.message,
      )
      await load()
      await refreshProjects()
    } catch (e: any) {
      setMessage(String(e.message || e))
    } finally {
      setGenerating(false)
    }
  }

  const toggle = (id: string) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const toggleAll = () => {
    if (selected.size === items.length) setSelected(new Set())
    else setSelected(new Set(items.map((i) => i.case_id)))
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-3 items-end justify-between">
        <div>
          <h1 className="font-display text-xl font-bold">Test Cases</h1>
          <p className="text-sm text-muted">
            {total} cases in <span className="font-semibold">{project?.name}</span> · imports land in this project and preserve IDs, expected results and history
          </p>
        </div>
        <div className="flex gap-2 items-center">
          <label className="inline-flex items-center">
            <input type="file" accept=".xlsx,.csv,.json" className="hidden" onChange={(e) => onImport(e.target.files?.[0])} />
            <span className="inline-flex h-10 cursor-pointer items-center rounded-md bg-navy-900 px-4 text-sm font-semibold text-white hover:bg-navy-800">
              {busy ? 'Importing…' : 'Import Excel/CSV/JSON'}
            </span>
          </label>
          <Button variant="secondary" disabled={generating || busy} onClick={() => onGeneratePreview()}>
            {generating ? 'Generating…' : 'Generate drafts (preview)'}
          </Button>
          <Button variant="secondary" disabled={generating || busy} onClick={() => onGenerateApply()}>
            {generating ? 'Generating…' : 'Generate & apply'}
          </Button>
          <Button
            variant="secondary"
            disabled={!selected.size}
            onClick={() => {
              localStorage.setItem(selectedCasesKey(project?.id), JSON.stringify([...selected]))
              setMessage(
                `Saved ${selected.size} case ID(s). This does not run tests. Open Automation Execution in the sidebar, confirm Case IDs are filled, then click Start Execution. (Optional: Script Generation → Generate Selected first.)`,
              )
            }}
          >
            Use selection ({selected.size})
          </Button>
        </div>
      </div>

      {message && <div className="rounded-lg border border-border bg-surface px-4 py-3 text-sm">{message}</div>}

      <div className="grid md:grid-cols-4 gap-3">
        <Input placeholder="Search ID, title, module…" value={filters.q} onChange={(e) => updateParam('q', e.target.value)} />
        <select className="h-10 rounded-md border border-border bg-surface px-3 text-sm" value={filters.module} onChange={(e) => updateParam('module', e.target.value)}>
          <option value="">All modules</option>
          {modules.map((m) => <option key={m} value={m}>{m}</option>)}
        </select>
        <select className="h-10 rounded-md border border-border bg-surface px-3 text-sm" value={filters.status} onChange={(e) => updateParam('status', e.target.value)}>
          <option value="">All statuses</option>
          {['pending', 'passed', 'failed', 'blocked', 'skipped', 'error'].map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        <select className="h-10 rounded-md border border-border bg-surface px-3 text-sm" value={filters.has_script} onChange={(e) => updateParam('has_script', e.target.value)}>
          <option value="">Script: any</option>
          <option value="true">Has script</option>
          <option value="false">No script</option>
        </select>
      </div>

      <div className="rounded-xl border border-border bg-surface overflow-auto">
        <table className="w-full text-sm">
          <thead className="bg-slate-50 dark:bg-slate-900/50 sticky top-0">
            <tr className="text-left text-muted border-b border-border">
              <th className="p-3"><input type="checkbox" checked={selected.size === items.length && items.length > 0} onChange={toggleAll} /></th>
              <th className="p-3">Case ID</th>
              <th>Module</th>
              <th>Title</th>
              <th>Type</th>
              <th>Priority</th>
              <th>Android</th>
              <th>Script</th>
            </tr>
          </thead>
          <tbody>
            {items.map((row) => (
              <tr key={row.case_id} className="border-b border-border/70 hover:bg-slate-50/70 dark:hover:bg-slate-900/30">
                <td className="p-3"><input type="checkbox" checked={selected.has(row.case_id)} onChange={() => toggle(row.case_id)} /></td>
                <td className="p-3 font-semibold text-navy-900 dark:text-white">
                  <button onClick={() => setDetail(row)}>{row.case_id}</button>
                </td>
                <td>{row.module}</td>
                <td className="max-w-md truncate">{row.title}</td>
                <td>{row.test_type}</td>
                <td>{row.priority}</td>
                <td><Badge className={statusBadge(row.android_status)}>{row.android_status}</Badge></td>
                <td>{row.has_script ? 'Yes' : 'No'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="flex items-center justify-between">
        <div className="text-sm text-muted">Page {filters.page}</div>
        <div className="flex gap-2">
          <Button variant="secondary" disabled={filters.page <= 1} onClick={() => updateParam('page', String(filters.page - 1))}>Previous</Button>
          <Button variant="secondary" disabled={filters.page * 50 >= total} onClick={() => updateParam('page', String(filters.page + 1))}>Next</Button>
        </div>
      </div>

      {detail && (
        <div className="fixed inset-0 bg-black/40 z-50 grid place-items-center p-4" onClick={() => setDetail(null)}>
          <div className="max-w-3xl w-full max-h-[85vh] overflow-auto rounded-xl bg-surface border border-border p-5 space-y-3" onClick={(e) => e.stopPropagation()}>
            <div className="flex justify-between gap-3">
              <div>
                <div className="font-display text-lg font-bold">{detail.case_id}</div>
                <div className="text-sm text-muted">{detail.title}</div>
              </div>
              <Button variant="ghost" onClick={() => setDetail(null)}>Close</Button>
            </div>
            <div className="grid md:grid-cols-2 gap-3 text-sm">
              <div><div className="text-muted">Module</div><div>{detail.module}</div></div>
              <div><div className="text-muted">Priority</div><div>{detail.priority}</div></div>
              <div className="md:col-span-2"><div className="text-muted">Preconditions</div><div className="whitespace-pre-wrap">{detail.preconditions}</div></div>
              <div className="md:col-span-2"><div className="text-muted">Steps</div><div className="whitespace-pre-wrap">{detail.steps}</div></div>
              <div className="md:col-span-2"><div className="text-muted">Expected Result</div><div className="whitespace-pre-wrap">{detail.expected_result}</div></div>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
