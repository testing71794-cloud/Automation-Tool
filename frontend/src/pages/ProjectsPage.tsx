import { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  AlertTriangle,
  Archive,
  ArchiveRestore,
  CheckCircle2,
  FolderKanban,
  LayoutGrid,
  List,
  Pencil,
  Plus,
  Search,
  Sparkles,
  Trash2,
  X,
  ArrowRight,
  Layers,
  ListChecks,
  FileCode2,
} from 'lucide-react'
import { api, type Project } from '@/lib/api'
import { useProject } from '@/lib/project'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Input } from '@/components/ui/input'
import {
  AlertBanner,
  EmptyState,
  KpiCard,
  PageHeader,
  ProgressBar,
  SectionCard,
} from '@/components/ui/card'
import { cn } from '@/lib/utils'

type ProjectFormState = {
  name: string
  description: string
  app_package: string
  bundle_id: string
  figma_file_url: string
}

const EMPTY_FORM: ProjectFormState = {
  name: '',
  description: '',
  app_package: '',
  bundle_id: '',
  figma_file_url: '',
}

function projectReadinessPct(p: Project) {
  const c = p.counts || {}
  const steps = [
    (c.screens ?? 0) > 0,
    (c.nav_flows ?? 0) > 0,
    (c.test_cases ?? 0) > 0,
    (c.approved_cases ?? 0) > 0,
    (c.verified_locators ?? 0) > 0,
    (c.scripts ?? 0) > 0,
    (c.executions ?? 0) > 0,
  ]
  return Math.round((steps.filter(Boolean).length / steps.length) * 100)
}

export function ProjectsPage() {
  const { project: activeProject, projects, switchProject, refresh } = useProject()
  const navigate = useNavigate()

  const [view, setView] = useState<'cards' | 'table'>('cards')
  const [search, setSearch] = useState('')
  const [statusFilter, setStatusFilter] = useState<'all' | 'active' | 'archived'>('active')
  const [modalMode, setModalMode] = useState<'create' | 'edit' | null>(null)
  const [editingId, setEditingId] = useState<number | null>(null)
  const [form, setForm] = useState<ProjectFormState>(EMPTY_FORM)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<Project | null>(null)
  const [deletePreview, setDeletePreview] = useState<{
    row_counts: Record<string, number>
    total_rows: number
    disk_dirs: string[]
    active_job: { table: string; job_id: string } | null
  } | null>(null)
  const [deleteConfirmText, setDeleteConfirmText] = useState('')
  const [deleteLoadingPreview, setDeleteLoadingPreview] = useState(false)

  const summary = useMemo(() => {
    let archived = 0
    let screens = 0
    let cases = 0
    let scripts = 0
    for (const p of projects) {
      if ((p.counts?.archived ?? 0) > 0) archived += 1
      screens += p.counts?.screens ?? 0
      cases += p.counts?.test_cases ?? 0
      scripts += p.counts?.cases_with_scripts ?? p.counts?.scripts ?? 0
    }
    return {
      total: projects.length,
      active: projects.length - archived,
      archived,
      screens,
      cases,
      scripts,
    }
  }, [projects])

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    return projects.filter((p) => {
      const isArchived = (p.counts?.archived ?? 0) > 0
      if (statusFilter === 'active' && isArchived) return false
      if (statusFilter === 'archived' && !isArchived) return false
      if (!q) return true
      return (
        p.name.toLowerCase().includes(q) ||
        p.slug.toLowerCase().includes(q) ||
        (p.description || '').toLowerCase().includes(q) ||
        (p.app_package || '').toLowerCase().includes(q) ||
        (p.bundle_id || '').toLowerCase().includes(q)
      )
    })
  }, [projects, search, statusFilter])

  const openCreate = () => {
    setForm(EMPTY_FORM)
    setEditingId(null)
    setModalMode('create')
    setError(null)
  }

  const openEdit = (p: Project) => {
    setForm({
      name: p.name,
      description: p.description || '',
      app_package: p.app_package || '',
      bundle_id: p.bundle_id || '',
      figma_file_url: p.figma_file_url || '',
    })
    setEditingId(p.id)
    setModalMode('edit')
    setError(null)
  }

  const onSaveForm = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!form.name.trim()) {
      setError('Project name is required.')
      return
    }
    setBusy(true)
    setError(null)
    setMessage(null)
    try {
      if (modalMode === 'create') {
        await api.createProject({
          name: form.name.trim(),
          description: form.description.trim() || undefined,
          app_package: form.app_package.trim() || undefined,
          bundle_id: form.bundle_id.trim() || undefined,
          figma_file_url: form.figma_file_url.trim() || undefined,
          activate: true,
        })
        await refresh()
        setMessage(`Project "${form.name.trim()}" created and set as active workspace.`)
      } else if (modalMode === 'edit' && editingId != null) {
        await api.updateProject(editingId, {
          name: form.name.trim(),
          description: form.description.trim(),
          app_package: form.app_package.trim(),
          bundle_id: form.bundle_id.trim(),
          figma_file_url: form.figma_file_url.trim(),
        })
        await refresh()
        setMessage(`Project "${form.name.trim()}" updated.`)
      }
      setModalMode(null)
    } catch (err: unknown) {
      setError(String((err as Error).message || err))
    } finally {
      setBusy(false)
    }
  }

  const onToggleArchive = async (p: Project) => {
    const isArchived = (p.counts?.archived ?? 0) > 0
    if (!isArchived && p.id === activeProject?.id && summary.active <= 1) {
      setError('Cannot archive the only active project. Create or unarchive another project first.')
      return
    }
    setBusy(true)
    setError(null)
    setMessage(null)
    try {
      await api.updateProject(p.id, { archived: !isArchived })
      await refresh()
      setMessage(isArchived ? `Restored "${p.name}" to active projects.` : `Archived "${p.name}".`)
    } catch (err: unknown) {
      setError(String((err as Error).message || err))
    } finally {
      setBusy(false)
    }
  }

  const onActivate = async (p: Project) => {
    if (p.id === activeProject?.id) return
    setBusy(true)
    setError(null)
    try {
      await switchProject(p.id)
      setMessage(`Switched active workspace to "${p.name}". All pages now enforce project_id=${p.id} isolation.`)
    } catch (err: unknown) {
      setError(String((err as Error).message || err))
    } finally {
      setBusy(false)
    }
  }

  const openHardDelete = async (p: Project) => {
    setDeleteTarget(p)
    setDeletePreview(null)
    setDeleteConfirmText('')
    setError(null)
    setMessage(null)
    setDeleteLoadingPreview(true)
    try {
      const preview = await api.previewHardDeleteProject(p.id)
      setDeletePreview(preview)
    } catch (err: unknown) {
      setError(String((err as Error).message || err))
      setDeleteTarget(null)
    } finally {
      setDeleteLoadingPreview(false)
    }
  }

  const onConfirmHardDelete = async () => {
    if (!deleteTarget || deleteConfirmText.trim() !== 'DELETE') return
    setBusy(true)
    setError(null)
    setMessage(null)
    try {
      const res = await api.hardDeleteProject(deleteTarget.id, 'DELETE', true)
      setDeleteTarget(null)
      setDeletePreview(null)
      setDeleteConfirmText('')
      await refresh()
      setMessage(res.message)
    } catch (err: unknown) {
      setError(String((err as Error).message || err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="space-y-6">
      <PageHeader
        title="Projects"
        subtitle="Manage isolated mobile automation workspaces across Android & iOS applications."
        badge={
          <Badge className="bg-blue-50 text-blue-700 border border-blue-200 dark:bg-blue-950/50 dark:text-blue-200 dark:border-blue-900">
            Strict Project Isolation
          </Badge>
        }
        actions={
          <Button onClick={openCreate}>
            <Plus className="h-4 w-4" />
            New Project
          </Button>
        }
      />

      {error && <AlertBanner tone="error" message={error} />}
      {message && <AlertBanner tone="success" message={message} />}

      {/* KPI Strip */}
      <div className="grid grid-cols-2 lg:grid-cols-5 gap-3">
        <KpiCard
          label="Total Projects"
          value={summary.total}
          hint={`${summary.active} active · ${summary.archived} archived`}
          icon={<FolderKanban className="h-4 w-4" />}
          onClick={() => setStatusFilter('all')}
          active={statusFilter === 'all'}
        />
        <KpiCard
          label="Active Projects"
          value={summary.active}
          hint="Available for execution"
          tone="pass"
          icon={<CheckCircle2 className="h-4 w-4" />}
          onClick={() => setStatusFilter('active')}
          active={statusFilter === 'active'}
        />
        <KpiCard
          label="Total Screens"
          value={summary.screens}
          hint="Across all projects"
          icon={<Layers className="h-4 w-4" />}
        />
        <KpiCard
          label="Total Test Cases"
          value={summary.cases}
          hint="Across all projects"
          icon={<ListChecks className="h-4 w-4" />}
        />
        <KpiCard
          label="Generated Scripts"
          value={summary.scripts}
          hint="Appium Python suites"
          tone="accent"
          icon={<FileCode2 className="h-4 w-4" />}
        />
      </div>

      {/* Create / Edit Project Drawer Card */}
      {modalMode && (
        <SectionCard
          title={modalMode === 'create' ? 'Create New Mobile Automation Project' : 'Edit Project Configuration'}
          subtitle="Configure app identifiers and Figma source URL. Every screen, test case, locator, script, and execution run stays isolated to this project."
          actions={
            <Button size="sm" variant="ghost" onClick={() => setModalMode(null)}>
              <X className="h-4 w-4" />
              Close
            </Button>
          }
        >
          <form onSubmit={onSaveForm} className="grid md:grid-cols-2 gap-4">
            <div className="space-y-1.5">
              <label className="block text-xs font-semibold text-muted">Project Name *</label>
              <Input
                value={form.name}
                onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))}
                placeholder="e.g., Retail Banking Mobile App"
                required
              />
            </div>
            <div className="space-y-1.5">
              <label className="block text-xs font-semibold text-muted">Description</label>
              <Input
                value={form.description}
                onChange={(e) => setForm((f) => ({ ...f, description: e.target.value }))}
                placeholder="Short scope summary for QA team"
              />
            </div>
            <div className="space-y-1.5">
              <label className="block text-xs font-semibold text-muted">Android App Package</label>
              <Input
                value={form.app_package}
                onChange={(e) => setForm((f) => ({ ...f, app_package: e.target.value }))}
                placeholder="com.company.mobileapp"
              />
            </div>
            <div className="space-y-1.5">
              <label className="block text-xs font-semibold text-muted">iOS Bundle ID</label>
              <Input
                value={form.bundle_id}
                onChange={(e) => setForm((f) => ({ ...f, bundle_id: e.target.value }))}
                placeholder="com.company.mobileapp.ios"
              />
            </div>
            <div className="md:col-span-2 space-y-1.5">
              <label className="block text-xs font-semibold text-muted">Figma File URL (optional)</label>
              <Input
                value={form.figma_file_url}
                onChange={(e) => setForm((f) => ({ ...f, figma_file_url: e.target.value }))}
                placeholder="https://www.figma.com/design/..."
              />
            </div>
            <div className="md:col-span-2 flex justify-end gap-2 pt-2">
              <Button type="button" variant="secondary" onClick={() => setModalMode(null)}>
                Cancel
              </Button>
              <Button type="submit" disabled={busy}>
                {busy ? 'Saving…' : modalMode === 'create' ? 'Create & Activate Project' : 'Save Changes'}
              </Button>
            </div>
          </form>
        </SectionCard>
      )}

      {/* Search, Filters & View Switch */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2 flex-1 min-w-[240px]">
          <div className="relative flex-1 max-w-sm">
            <Search className="h-4 w-4 text-muted absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
            <Input
              className="pl-9"
              placeholder="Search projects by name, slug, package…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
          <div className="inline-flex rounded-lg border border-border bg-surface p-0.5 text-xs">
            {(['active', 'archived', 'all'] as const).map((tab) => (
              <button
                key={tab}
                type="button"
                onClick={() => setStatusFilter(tab)}
                className={cn(
                  'rounded-md px-3 py-1.5 font-medium capitalize transition',
                  statusFilter === tab
                    ? 'bg-navy-900 text-white dark:bg-accent'
                    : 'text-muted hover:text-navy-950 dark:hover:text-white',
                )}
              >
                {tab}
              </button>
            ))}
          </div>
        </div>

        <div className="inline-flex rounded-lg border border-border bg-surface p-0.5">
          <button
            type="button"
            onClick={() => setView('cards')}
            aria-label="Card view"
            className={cn(
              'rounded-md px-2.5 py-1.5 text-xs font-medium inline-flex items-center gap-1.5 transition',
              view === 'cards' ? 'bg-navy-900 text-white dark:bg-accent' : 'text-muted hover:text-navy-950 dark:hover:text-white',
            )}
          >
            <LayoutGrid className="h-3.5 w-3.5" />
            Cards
          </button>
          <button
            type="button"
            onClick={() => setView('table')}
            aria-label="Table view"
            className={cn(
              'rounded-md px-2.5 py-1.5 text-xs font-medium inline-flex items-center gap-1.5 transition',
              view === 'table' ? 'bg-navy-900 text-white dark:bg-accent' : 'text-muted hover:text-navy-950 dark:hover:text-white',
            )}
          >
            <List className="h-3.5 w-3.5" />
            Table
          </button>
        </div>
      </div>

      {/* Project List */}
      {filtered.length === 0 ? (
        <EmptyState
          icon={<FolderKanban className="h-8 w-8" />}
          title="No matching projects"
          description="Adjust your filter or create a new project workspace to start importing Figma screens and generating Appium Python suites."
          action={<Button onClick={openCreate}>Create Project</Button>}
        />
      ) : view === 'cards' ? (
        <div className="grid md:grid-cols-2 xl:grid-cols-3 gap-4">
          {filtered.map((p) => {
            const isCurrent = p.id === activeProject?.id
            const isArchived = (p.counts?.archived ?? 0) > 0
            const c = p.counts || {}
            const readiness = projectReadinessPct(p)
            const approvedPct =
              (c.test_cases ?? 0) > 0 ? Math.round(((c.approved_cases ?? 0) / (c.test_cases ?? 1)) * 100) : 0
            const verifiedPct =
              (c.locators ?? 0) > 0 ? Math.round(((c.verified_locators ?? 0) / (c.locators ?? 1)) * 100) : 0

            return (
              <div
                key={p.id}
                className={cn(
                  'rounded-xl border bg-surface p-5 shadow-2xs flex flex-col justify-between gap-4 transition',
                  isCurrent ? 'border-accent ring-1 ring-accent/30' : 'border-border hover:border-slate-300 dark:hover:border-slate-700',
                  isArchived && 'opacity-75',
                )}
              >
                <div className="space-y-3">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2 flex-wrap">
                        <h3 className="font-display text-base font-bold text-navy-950 dark:text-white truncate">
                          {p.name}
                        </h3>
                        {isCurrent && (
                          <Badge className="bg-blue-50 text-blue-700 border border-blue-200 dark:bg-blue-950/60 dark:text-blue-200 dark:border-blue-800">
                            Active Workspace
                          </Badge>
                        )}
                        {isArchived && (
                          <Badge className="bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                            Archived
                          </Badge>
                        )}
                      </div>
                      <div className="text-xs text-muted mt-0.5 truncate">
                        {p.description || p.app_package || p.bundle_id || `slug: ${p.slug}`}
                      </div>
                    </div>
                    <div className="flex items-center gap-1 shrink-0">
                      <Button size="icon" variant="ghost" title="Edit project" onClick={() => openEdit(p)}>
                        <Pencil className="h-3.5 w-3.5" />
                      </Button>
                      <Button
                        size="icon"
                        variant="ghost"
                        title={isArchived ? 'Restore project' : 'Archive project'}
                        disabled={busy}
                        onClick={() => onToggleArchive(p)}
                      >
                        {isArchived ? <ArchiveRestore className="h-3.5 w-3.5" /> : <Archive className="h-3.5 w-3.5" />}
                      </Button>
                      <Button
                        size="icon"
                        variant="ghost"
                        className="text-red-600 hover:text-red-700 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/40"
                        title="Hard delete project and all associated data"
                        disabled={busy}
                        onClick={() => openHardDelete(p)}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </Button>
                    </div>
                  </div>

                  {/* Counters Grid */}
                  <div className="grid grid-cols-3 gap-2 text-center">
                    <div className="rounded-lg border border-border/80 bg-slate-50/70 dark:bg-slate-900/40 px-2 py-2">
                      <div className="text-[10px] uppercase text-muted">Screens</div>
                      <div className="font-display text-base font-bold tabular-nums">{c.screens ?? 0}</div>
                    </div>
                    <div className="rounded-lg border border-border/80 bg-slate-50/70 dark:bg-slate-900/40 px-2 py-2">
                      <div className="text-[10px] uppercase text-muted">Cases</div>
                      <div className="font-display text-base font-bold tabular-nums">{c.test_cases ?? 0}</div>
                    </div>
                    <div
                      className="rounded-lg border border-border/80 bg-slate-50/70 dark:bg-slate-900/40 px-2 py-2"
                      title={`${c.android_scripts ?? 0} Android · ${c.ios_scripts ?? 0} iOS · ${c.total_script_files ?? c.scripts ?? 0} total files`}
                    >
                      <div className="text-[10px] uppercase text-muted">Scripts</div>
                      <div className="font-display text-base font-bold tabular-nums">
                        {c.cases_with_scripts ?? c.scripts ?? 0}
                      </div>
                      {(c.total_script_files ?? 0) > (c.cases_with_scripts ?? c.scripts ?? 0) && (
                        <div className="text-[9px] text-muted tabular-nums">
                          {c.android_scripts ?? 0}A · {c.ios_scripts ?? 0}i
                        </div>
                      )}
                    </div>
                  </div>

                  {/* Readiness Progress */}
                  <div className="space-y-2 pt-1">
                    <ProgressBar
                      pct={readiness}
                      tone={readiness >= 70 ? 'pass' : 'accent'}
                      label="Pipeline Stage Readiness"
                    />
                    <div className="flex items-center justify-between text-[11px] text-muted">
                      <span>Approved cases: {c.approved_cases ?? 0} ({approvedPct}%)</span>
                      <span>Verified locators: {c.verified_locators ?? 0} ({verifiedPct}%)</span>
                    </div>
                  </div>
                </div>

                <div className="flex items-center justify-between gap-2 pt-3 border-t border-border/70">
                  {isCurrent ? (
                    <Button size="sm" variant="accent" onClick={() => navigate('/workflow')}>
                      <Sparkles className="h-3.5 w-3.5" />
                      Open Workflow
                    </Button>
                  ) : (
                    <Button size="sm" variant="secondary" disabled={busy} onClick={() => onActivate(p)}>
                      Switch Workspace
                    </Button>
                  )}
                  <button
                    type="button"
                    onClick={async () => {
                      if (!isCurrent) await onActivate(p)
                      navigate('/')
                    }}
                    className="inline-flex items-center gap-1 text-xs font-medium text-accent hover:underline"
                  >
                    Dashboard
                    <ArrowRight className="h-3.5 w-3.5" />
                  </button>
                </div>
              </div>
            )
          })}
        </div>
      ) : (
        <SectionCard bodyClassName="p-0">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border bg-slate-50/70 dark:bg-slate-900/40 text-left text-xs uppercase tracking-wide text-muted">
                  <th className="py-3 px-4">Project</th>
                  <th className="py-3 px-3">Package / Bundle</th>
                  <th className="py-3 px-3 text-right">Screens</th>
                  <th className="py-3 px-3 text-right">Cases (Approved)</th>
                  <th className="py-3 px-3 text-right">Locators (Verified)</th>
                  <th className="py-3 px-3 text-right">Scripts</th>
                  <th className="py-3 px-3 text-right">Runs</th>
                  <th className="py-3 px-3">Readiness</th>
                  <th className="py-3 px-4 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-border/70">
                {filtered.map((p) => {
                  const isCurrent = p.id === activeProject?.id
                  const isArchived = (p.counts?.archived ?? 0) > 0
                  const c = p.counts || {}
                  const readiness = projectReadinessPct(p)
                  return (
                    <tr key={p.id} className="hover:bg-slate-50/60 dark:hover:bg-slate-900/30">
                      <td className="py-3 px-4">
                        <div className="flex items-center gap-2">
                          <span className="font-semibold text-navy-950 dark:text-white">{p.name}</span>
                          {isCurrent && (
                            <Badge className="bg-blue-50 text-blue-700 border border-blue-200 dark:bg-blue-950/60 dark:text-blue-200">
                              Active
                            </Badge>
                          )}
                          {isArchived && <Badge className="bg-slate-100 text-slate-600">Archived</Badge>}
                        </div>
                        {p.description && <div className="text-xs text-muted truncate max-w-xs">{p.description}</div>}
                      </td>
                      <td className="py-3 px-3 text-xs font-mono text-muted">
                        {p.app_package || p.bundle_id || '—'}
                      </td>
                      <td className="py-3 px-3 text-right tabular-nums">{c.screens ?? 0}</td>
                      <td className="py-3 px-3 text-right tabular-nums">
                        {c.test_cases ?? 0} <span className="text-xs text-muted">({c.approved_cases ?? 0})</span>
                      </td>
                      <td className="py-3 px-3 text-right tabular-nums">
                        {c.locators ?? 0} <span className="text-xs text-muted">({c.verified_locators ?? 0})</span>
                      </td>
                      <td
                        className="py-3 px-3 text-right tabular-nums"
                        title={`${c.android_scripts ?? 0} Android · ${c.ios_scripts ?? 0} iOS · ${c.total_script_files ?? c.scripts ?? 0} total files`}
                      >
                        {c.cases_with_scripts ?? c.scripts ?? 0}
                        {(c.total_script_files ?? 0) > (c.cases_with_scripts ?? c.scripts ?? 0) && (
                          <span className="ml-1 text-[11px] text-muted">
                            ({c.android_scripts ?? 0}A/{c.ios_scripts ?? 0}i)
                          </span>
                        )}
                      </td>
                      <td className="py-3 px-3 text-right tabular-nums">{c.executions ?? 0}</td>
                      <td className="py-3 px-3 w-36">
                        <ProgressBar pct={readiness} tone={readiness >= 70 ? 'pass' : 'accent'} />
                      </td>
                      <td className="py-3 px-4 text-right whitespace-nowrap">
                        <div className="inline-flex items-center gap-1.5">
                          {!isCurrent && (
                            <Button size="sm" variant="secondary" disabled={busy} onClick={() => onActivate(p)}>
                              Activate
                            </Button>
                          )}
                          <Button size="sm" variant="ghost" onClick={() => openEdit(p)}>
                            Edit
                          </Button>
                          <Button size="sm" variant="ghost" disabled={busy} onClick={() => onToggleArchive(p)}>
                            {isArchived ? 'Restore' : 'Archive'}
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            className="text-red-600 hover:text-red-700 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/40"
                            disabled={busy}
                            onClick={() => openHardDelete(p)}
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                            Hard Delete
                          </Button>
                        </div>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </SectionCard>
      )}

      {/* Hard Delete Confirmation Modal */}
      {deleteTarget && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-xs">
          <div className="w-full max-w-lg rounded-2xl border border-red-200 dark:border-red-900 bg-surface p-6 shadow-xl space-y-4">
            <div className="flex items-start justify-between gap-3">
              <div className="flex items-center gap-2.5 text-red-600 dark:text-red-400">
                <AlertTriangle className="h-5 w-5 shrink-0" />
                <h3 className="font-display text-lg font-bold">
                  Permanently Delete &ldquo;{deleteTarget.name}&rdquo;?
                </h3>
              </div>
              <Button
                size="icon"
                variant="ghost"
                disabled={busy}
                onClick={() => {
                  setDeleteTarget(null)
                  setDeletePreview(null)
                }}
              >
                <X className="h-4 w-4" />
              </Button>
            </div>

            <p className="text-sm text-muted">
              This will permanently remove the project and <strong>all associated data</strong> (Figma snapshots,
              screens, elements, locators, navigation flows, DFD records, QA clarifications, test cases, scripts,
              executions, project-scoped knowledge, and project artifact folders). An automatic SQLite backup is
              saved to <code className="text-xs">data/backups/</code> before deletion. Other projects and global
              knowledge rules are not affected.
            </p>

            {deleteLoadingPreview ? (
              <div className="rounded-lg border border-border bg-slate-50/70 dark:bg-slate-900/40 p-3 text-xs text-muted">
                Calculating project records and artifact folders…
              </div>
            ) : deletePreview ? (
              <div className="space-y-2.5 text-xs">
                {deletePreview.active_job && (
                  <AlertBanner
                    tone="error"
                    message={`Blocked: a job is currently running (${deletePreview.active_job.table} ${deletePreview.active_job.job_id}). Cancel or wait for it before deleting.`}
                  />
                )}
                <div className="rounded-lg border border-border bg-slate-50/70 dark:bg-slate-900/40 p-3 space-y-1.5 max-h-44 overflow-y-auto">
                  <div className="font-semibold text-navy-950 dark:text-white">
                    Total database rows to delete: {deletePreview.total_rows}
                  </div>
                  {Object.keys(deletePreview.row_counts).length > 0 ? (
                    <div className="grid grid-cols-2 gap-x-4 gap-y-0.5 text-muted">
                      {Object.entries(deletePreview.row_counts).map(([tbl, cnt]) => (
                        <div key={tbl} className="flex justify-between">
                          <span className="font-mono">{tbl}</span>
                          <span className="tabular-nums font-medium">{cnt}</span>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <div className="text-muted">No child rows (project row only).</div>
                  )}
                  {deletePreview.disk_dirs.length > 0 && (
                    <div className="pt-1.5 border-t border-border/70">
                      <div className="font-semibold text-navy-950 dark:text-white">
                        Artifact folders to remove ({deletePreview.disk_dirs.length}):
                      </div>
                      <ul className="list-disc pl-4 text-muted font-mono text-[11px] space-y-0.5 mt-0.5">
                        {deletePreview.disk_dirs.map((dir) => (
                          <li key={dir} className="truncate" title={dir}>
                            {dir}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                </div>
              </div>
            ) : null}

            <div className="space-y-1.5">
              <label className="text-xs font-medium text-navy-950 dark:text-white">
                Type <code className="font-mono font-bold text-red-600 dark:text-red-400">DELETE</code> to confirm
              </label>
              <Input
                value={deleteConfirmText}
                onChange={(e) => setDeleteConfirmText(e.target.value)}
                placeholder="DELETE"
                disabled={busy || Boolean(deletePreview?.active_job)}
              />
            </div>

            <div className="flex items-center justify-end gap-2 pt-2">
              <Button
                variant="secondary"
                disabled={busy}
                onClick={() => {
                  setDeleteTarget(null)
                  setDeletePreview(null)
                }}
              >
                Cancel
              </Button>
              <Button
                className="bg-red-600 hover:bg-red-700 text-white"
                disabled={
                  busy ||
                  deleteLoadingPreview ||
                  Boolean(deletePreview?.active_job) ||
                  deleteConfirmText.trim() !== 'DELETE'
                }
                onClick={onConfirmHardDelete}
              >
                <Trash2 className="h-4 w-4" />
                {busy ? 'Deleting…' : 'Hard Delete Project'}
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
