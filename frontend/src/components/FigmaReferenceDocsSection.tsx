import { useCallback, useEffect, useRef, useState } from 'react'
import { FileUp, RefreshCw, Wand2 } from 'lucide-react'
import { api, type ReferenceDoc, type ReferenceReport } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { AlertBanner, SectionCard } from '@/components/ui/card'

function fmtBytes(n?: number | null) {
  if (!n) return '—'
  return n > 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${Math.round(n / 1024)} KB`
}

export function FigmaReferenceDocsSection({ projectId }: { projectId?: number | null }) {
  const [docs, setDocs] = useState<ReferenceDoc[]>([])
  const [report, setReport] = useState<ReferenceReport | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)

  const load = useCallback(async () => {
    if (!projectId) return
    const [d, r] = await Promise.all([api.referenceDocs(), api.referenceReport()])
    setDocs(d.items)
    setReport(r)
  }, [projectId])

  useEffect(() => {
    load().catch((e) => setError(String(e.message || e)))
  }, [load])

  const upload = async (files: FileList | null) => {
    if (!files?.length) return
    setBusy('upload')
    setError(null)
    const notes: string[] = []
    try {
      for (const f of Array.from(files)) notes.push((await api.uploadReferenceDoc(f)).message)
      setMessage(notes.join(' '))
      await load()
    } catch (e: any) {
      setError(String(e.message || e))
    } finally {
      setBusy(null)
      if (fileRef.current) fileRef.current.value = ''
    }
  }

  const apply = async () => {
    setBusy('apply')
    setError(null)
    try {
      const res = await api.applyReferenceDocs()
      setMessage(
        `Updated ${res.enriched.updated_case_ids.length} test case(s), created ${res.created.inserted ?? 0} draft case(s), ` +
          `${res.qa_clarifications.created_ids.length} new QA clarification(s).`,
      )
      await load()
    } catch (e: any) {
      setError(String(e.message || e))
    } finally {
      setBusy(null)
    }
  }

  const missing = report?.by_document.flatMap((d) => d.missing.map((m) => ({ ...m, document: d.document }))) ?? []

  return (
    <SectionCard
      title="Figma export references (source of truth for content & flows)"
      subtitle="PDF / PNG / JPG / ZIP exports from Figma. Used for expected texts, flows and error copy — never for locators (Figma JSON/REST only)."
      actions={
        <>
          <input
            ref={fileRef}
            type="file"
            multiple
            accept=".pdf,.png,.jpg,.jpeg,.zip"
            className="hidden"
            onChange={(e) => upload(e.target.files)}
          />
          <Button size="sm" variant="secondary" disabled={!!busy} onClick={() => fileRef.current?.click()}>
            <FileUp className="h-3.5 w-3.5" />
            {busy === 'upload' ? 'Uploading…' : 'Upload export'}
          </Button>
          <Button size="sm" disabled={!!busy || !docs.length} onClick={apply}>
            <Wand2 className="h-3.5 w-3.5" />
            {busy === 'apply' ? 'Applying…' : 'Apply to test cases'}
          </Button>
          <Button size="sm" variant="secondary" disabled={!!busy} onClick={() => load().catch((e) => setError(String(e.message || e)))}>
            <RefreshCw className="h-3.5 w-3.5" />
          </Button>
        </>
      }
      bodyClassName="p-4 space-y-4"
    >
      {error && <AlertBanner tone="error" message={error} />}
      {message && <AlertBanner tone="success" message={message} />}
      {docs.length === 0 ? (
        <p className="text-sm text-muted">No Figma export references stored for this project yet.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="text-left text-muted">
              <tr>
                <th className="py-1 pr-3">Document</th>
                <th className="py-1 pr-3">Version</th>
                <th className="py-1 pr-3">File</th>
                <th className="py-1 pr-3">Size</th>
                <th className="py-1 pr-3">Frames</th>
                <th className="py-1 pr-3">Error copy</th>
                <th className="py-1 pr-3">Parse</th>
                <th className="py-1 pr-3">SHA-256</th>
              </tr>
            </thead>
            <tbody>
              {docs.map((d) => (
                <tr key={d.id} className="border-t border-slate-100 dark:border-slate-800">
                  <td className="py-1 pr-3 font-medium">
                    {d.document} {!d.current && <Badge className="ml-1">superseded</Badge>}
                  </td>
                  <td className="py-1 pr-3">v{d.version_no}</td>
                  <td className="py-1 pr-3">
                    <a className="underline" href={api.referenceDocFileUrl(d.id)}>
                      {d.filename}
                    </a>
                    {d.aliases.length > 0 && <span className="text-muted"> (+{d.aliases.length} identical export)</span>}
                  </td>
                  <td className="py-1 pr-3">{fmtBytes(d.size_bytes)}</td>
                  <td className="py-1 pr-3">{d.frame_count}</td>
                  <td className="py-1 pr-3">{d.error_message_count}</td>
                  <td className="py-1 pr-3">{d.parse_status}</td>
                  <td className="py-1 pr-3 font-mono" title={d.sha256 ?? ''}>
                    {(d.sha256 ?? '').slice(0, 12)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {report && report.frames_total > 0 && (
        <div className="space-y-2">
          <div className="flex flex-wrap gap-2 text-xs">
            <Badge>{report.frames_total} frames</Badge>
            <Badge>{report.counts.mapped} mapped to Figma screens</Badge>
            <Badge>{report.counts.ambiguous} ambiguous (QA)</Badge>
            <Badge>{report.counts.missing} missing from Figma JSON</Badge>
            <Badge>{report.mapped_without_element_data} mapped without element data</Badge>
          </div>
          {missing.length > 0 && (
            <details className="text-xs">
              <summary className="cursor-pointer font-medium">Missing screens to request ({missing.length})</summary>
              {report.by_document
                .filter((d) => d.missing.length)
                .map((d) => (
                  <div key={d.document} className="mt-2">
                    <div className="font-semibold">
                      {d.document} — {d.missing.length} missing
                    </div>
                    <ul className="list-disc pl-5">
                      {d.missing.map((m) => (
                        <li key={m.code}>
                          {m.title}
                          {m.removed_in_design ? ' (marked removed in design)' : ''}
                        </li>
                      ))}
                    </ul>
                  </div>
                ))}
            </details>
          )}
        </div>
      )}
    </SectionCard>
  )
}
