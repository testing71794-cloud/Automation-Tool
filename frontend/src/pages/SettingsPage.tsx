import { useEffect, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import {
  BookOpen,
  Bot,
  Cpu,
  Database,
  Download,
  GitBranch,
  LogOut,
  ShieldCheck,
  Sparkles,
  UserCheck,
  Users,
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Badge } from '@/components/ui/badge'
import { AiConfigurationPanel } from '@/components/AiConfigurationPanel'
import {
  AlertBanner,
  KpiCard,
  PageHeader,
  SectionCard,
} from '@/components/ui/card'
import {
  api,
  type FigmaConfig,
  type ProjectMembership,
  type RoleOption,
  type UserSummary,
  type WorkerSummary,
} from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { useProject } from '@/lib/project'
import { cn } from '@/lib/utils'

type AdminTab = 'account' | 'database' | 'integrations' | 'ai' | 'workers' | 'users' | 'readiness'

export function SettingsPage() {
  const { session, logout } = useAuth()
  const { project } = useProject()
  const [tab, setTab] = useState<AdminTab>('account')
  const [memberships, setMemberships] = useState<ProjectMembership[]>([])
  const [roles, setRoles] = useState<RoleOption[]>([])
  const [users, setUsers] = useState<UserSummary[]>([])
  const [email, setEmail] = useState('')
  const [roleSlug, setRoleSlug] = useState('qa_engineer')
  const [userSearch, setUserSearch] = useState('')
  const [showCreateUser, setShowCreateUser] = useState(false)
  const [newUserEmail, setNewUserEmail] = useState('')
  const [newUserName, setNewUserName] = useState('')
  const [newUserPassword, setNewUserPassword] = useState('')
  const [newUserRole, setNewUserRole] = useState('qa_engineer')
  const [userNotFoundEmail, setUserNotFoundEmail] = useState<string | null>(null)
  const [msg, setMsg] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [workers, setWorkers] = useState<WorkerSummary[]>([])
  const [iosAppiumUrl, setIosAppiumUrl] = useState('')
  const [iosPreferredUdid, setIosPreferredUdid] = useState('')
  const [iosSshUser, setIosSshUser] = useState('')
  const [iosConfigBusy, setIosConfigBusy] = useState(false)
  const [figmaCfg, setFigmaCfg] = useState<FigmaConfig | null>(null)
  const [dbHealth, setDbHealth] = useState<Awaited<ReturnType<typeof api.databaseHealth>> | null>(null)
  const [deployGates, setDeployGates] = useState<Awaited<ReturnType<typeof api.deploymentGates>> | null>(null)
  const [acceptance, setAcceptance] = useState<Awaited<ReturnType<typeof api.acceptanceChecklist>> | null>(null)

  const isAdmin = session?.user.platform_role_slug === 'administrator'

  useEffect(() => {
    if (!project) return
    api.projectMemberships(project.id).then(setMemberships).catch(() => setMemberships([]))
    api.authRoles().then(setRoles).catch(() => setRoles([]))
    if (isAdmin) api.authUsers().then(setUsers).catch(() => setUsers([]))
    api.workers().then((r) => setWorkers(r.items)).catch(() => setWorkers([]))
    if (isAdmin) {
      api.iosExecutionConfig(project.id).then((cfg) => {
        setIosAppiumUrl(cfg.global_appium_url || cfg.appium_url || '')
        setIosPreferredUdid(cfg.preferred_device_udid || cfg.device_udid || '')
        setIosSshUser(cfg.ssh_user || '')
      }).catch(() => {
        setIosAppiumUrl('')
        setIosPreferredUdid('')
        setIosSshUser('')
      })
    }
    api.figmaConfig().then(setFigmaCfg).catch(() => setFigmaCfg(null))
    api.databaseHealth().then(setDbHealth).catch(() => setDbHealth(null))
    api.deploymentGates().then(setDeployGates).catch(() => setDeployGates(null))
    api.acceptanceChecklist().then(setAcceptance).catch(() => setAcceptance(null))
  }, [project, isAdmin])

  const reloadUsers = async (query = userSearch) => {
    if (!isAdmin) return
    const rows = await api.authUsers(query || undefined).catch(() => [])
    setUsers(rows)
  }

  const addMember = async (e: FormEvent) => {
    e.preventDefault()
    if (!project) return
    setErr(null)
    setMsg(null)
    setUserNotFoundEmail(null)
    try {
      const row = await api.addProjectMembership(project.id, { user_email: email.trim(), role_slug: roleSlug })
      setMemberships((prev) => [...prev.filter((m) => m.user_id !== row.user_id), row])
      setEmail('')
      setMsg(`Added ${row.user_email} as ${row.role_label} on ${project.name}.`)
    } catch (ex: unknown) {
      const txt = String((ex as Error).message || ex)
      setErr(txt)
      if (/user not found/i.test(txt)) {
        setUserNotFoundEmail(email.trim())
      }
    }
  }

  const onCreateUser = async (e: FormEvent) => {
    e.preventDefault()
    setErr(null)
    setMsg(null)
    try {
      const created = await api.createUser({
        email: newUserEmail.trim(),
        display_name: newUserName.trim() || newUserEmail.trim(),
        password: newUserPassword,
        platform_role_slug: newUserRole === 'project_only' ? null : newUserRole,
      })
      if (project) {
        try {
          const m = await api.addProjectMembership(project.id, {
            user_email: created.email,
            role_slug: roleSlug,
          })
          setMemberships((prev) => [...prev.filter((x) => x.user_id !== m.user_id), m])
        } catch {
          /* optional assignment */
        }
      }
      setMsg(`Created user ${created.email} and assigned to ${project?.name || 'portal'}.`)
      setShowCreateUser(false)
      setUserNotFoundEmail(null)
      setNewUserEmail('')
      setNewUserName('')
      setNewUserPassword('')
      await reloadUsers()
    } catch (ex: unknown) {
      setErr(String((ex as Error).message || ex))
    }
  }

  const onChangeMemberRole = async (userId: number, nextRole: string) => {
    if (!project) return
    setErr(null)
    try {
      const updated = await api.updateProjectMembership(project.id, userId, { role_slug: nextRole })
      setMemberships((prev) => prev.map((m) => (m.user_id === userId ? updated : m)))
      setMsg(`Updated role for ${updated.user_email} to ${updated.role_label}.`)
    } catch (ex: unknown) {
      setErr(String((ex as Error).message || ex))
    }
  }

  const onToggleUserActive = async (u: UserSummary) => {
    setErr(null)
    try {
      const updated = await api.updateUser(u.id, { is_active: !u.is_active })
      setUsers((prev) => prev.map((x) => (x.id === u.id ? updated : x)))
      setMsg(updated.is_active ? `Reactivated ${updated.email}.` : `Deactivated ${updated.email}.`)
    } catch (ex: unknown) {
      setErr(String((ex as Error).message || ex))
    }
  }

  const onResetPassword = async (u: UserSummary) => {
    const pw = window.prompt(`Enter a new password (min 8 chars) for ${u.email}:`)
    if (!pw) return
    setErr(null)
    try {
      await api.updateUser(u.id, { new_password: pw })
      setMsg(`Password updated for ${u.email}.`)
    } catch (ex: unknown) {
      setErr(String((ex as Error).message || ex))
    }
  }

  const onSaveIosExecutionConfig = async (e: FormEvent) => {
    e.preventDefault()
    if (!project || !isAdmin) return
    setErr(null)
    setMsg(null)
    setIosConfigBusy(true)
    try {
      // project_id is only for auth/context; Appium URL is stored portal-wide.
      const cfg = await api.saveIosExecutionConfig(project.id, {
        appium_url: iosAppiumUrl.trim(),
        preferred_device_udid: iosPreferredUdid.trim() || undefined,
        ssh_user: iosSshUser.trim(),
        project_override: false,
      })
      setIosAppiumUrl(cfg.global_appium_url || cfg.appium_url)
      setIosPreferredUdid(cfg.preferred_device_udid || cfg.device_udid || '')
      setIosSshUser(cfg.ssh_user || '')
      setMsg(
        cfg.global_appium_url
          ? 'Saved portal-wide Mac Appium URL. Select any connected iPhone on Automation Execution for each run.'
          : 'Cleared portal-wide Mac Appium override — using local/process default (typically http://127.0.0.1:4723). Select any connected iPhone on Automation Execution.',
      )
    } catch (ex: unknown) {
      setErr(String((ex as Error).message || ex))
    } finally {
      setIosConfigBusy(false)
    }
  }

  const tabs: Array<{ id: AdminTab; label: string; icon: typeof UserCheck }> = [
    { id: 'account', label: 'Account', icon: UserCheck },
    { id: 'database', label: 'Database Health', icon: Database },
    { id: 'integrations', label: 'Figma & AI', icon: GitBranch },
    { id: 'ai', label: 'AI Configuration', icon: Bot },
    { id: 'workers', label: 'Devices & Workers', icon: Cpu },
    { id: 'users', label: 'Users & Permissions', icon: Users },
    { id: 'readiness', label: 'Platform Readiness', icon: ShieldCheck },
  ]

  return (
    <div className="space-y-6">
      <PageHeader
        title="Settings & Administration"
        subtitle="Manage account sessions, database health, Figma & AI (Cursor primary, Gemini fallback) configuration, workers, and project RBAC."
        actions={
          <Button variant="secondary" size="sm" asChild>
            <Link to="/settings/knowledge">
              <BookOpen className="h-3.5 w-3.5" />
              Knowledge Base
            </Link>
          </Button>
        }
      />

      {/* Tab Strip */}
      <div className="flex flex-wrap gap-1.5 border-b border-border pb-3">
        {tabs.map((t) => {
          const Icon = t.icon
          const active = tab === t.id
          return (
            <button
              key={t.id}
              type="button"
              onClick={() => setTab(t.id)}
              className={cn(
                'inline-flex items-center gap-2 rounded-lg px-3.5 py-2 text-xs font-semibold transition',
                active
                  ? 'bg-navy-900 text-white dark:bg-accent'
                  : 'border border-border bg-surface text-muted hover:text-navy-950 dark:hover:text-white',
              )}
            >
              <Icon className="h-3.5 w-3.5" />
              {t.label}
            </button>
          )
        })}
      </div>

      {/* Account Tab */}
      {tab === 'account' && (
        <SectionCard
          title="Active Session & Account"
          subtitle="Authenticated via HttpOnly local session cookie"
          actions={
            <Button variant="danger" size="sm" onClick={() => logout().catch(() => undefined)}>
              <LogOut className="h-3.5 w-3.5" />
              Sign Out
            </Button>
          }
        >
          {session ? (
            <div className="grid sm:grid-cols-3 gap-4 text-sm">
              <div className="rounded-xl border border-border p-4">
                <div className="text-xs text-muted">Display Name</div>
                <div className="font-semibold mt-1">{session.user.display_name}</div>
              </div>
              <div className="rounded-xl border border-border p-4">
                <div className="text-xs text-muted">Email</div>
                <div className="font-mono text-xs mt-1.5">{session.user.email}</div>
              </div>
              <div className="rounded-xl border border-border p-4">
                <div className="text-xs text-muted">Role on Active Project</div>
                <div className="mt-1">
                  <Badge className="bg-blue-50 text-blue-700 border border-blue-200 dark:bg-blue-950/60 dark:text-blue-200">
                    {session.role_label || session.user.platform_role || 'Member'}
                  </Badge>
                </div>
              </div>
            </div>
          ) : null}
        </SectionCard>
      )}

      {/* Database Health Tab */}
      {tab === 'database' && (
        <div className="space-y-4">
          <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
            <KpiCard
              label="Active Dialect"
              value={dbHealth ? dbHealth.dialect.toUpperCase() : '—'}
              hint={`Schema version v${dbHealth?.schema_version ?? '—'}`}
              tone="accent"
            />
            <KpiCard
              label="Integrity Check"
              value={dbHealth ? (dbHealth.foreign_keys_ok && dbHealth.integrity === 'ok' ? 'Healthy' : 'Check') : '—'}
              hint={`PRAGMA quick_check: ${dbHealth?.integrity ?? '—'}`}
              tone={dbHealth?.foreign_keys_ok ? 'pass' : 'fail'}
            />
            <KpiCard
              label="Tables & Projects"
              value={dbHealth ? `${dbHealth.table_count} tables` : '—'}
              hint={`${dbHealth?.project_count ?? 0} isolated project(s)`}
            />
            <KpiCard
              label="PostgreSQL Ready"
              value={dbHealth?.postgresql_ddl_ready ? 'Ready' : 'Pending'}
              hint={`${dbHealth?.postgresql_ddl_statements ?? 0} portable DDL statements`}
              tone="pass"
            />
          </div>

          <SectionCard
            title="Storage & Backup Verification"
            subtitle="Authoritative SQLite database with timestamped pre-migration backups and PostgreSQL portability"
          >
            <div className="grid md:grid-cols-2 gap-4 text-xs">
              <div className="rounded-xl border border-border p-4 space-y-1.5">
                <div className="font-semibold text-sm">Backup Inventory</div>
                <div className="text-muted">
                  Total backups under <code>data/backups/</code>:{' '}
                  <strong className="text-navy-950 dark:text-white">{dbHealth?.backup_count ?? 0}</strong>
                </div>
                <div className="text-muted">
                  Latest backup:{' '}
                  <code className="text-navy-950 dark:text-white">{dbHealth?.latest_backup || 'None yet'}</code>
                </div>
              </div>
              <div className="rounded-xl border border-border p-4 space-y-1.5">
                <div className="font-semibold text-sm">Schema Tables ({dbHealth?.tables?.length ?? 0})</div>
                <div className="flex flex-wrap gap-1.5 pt-1">
                  {(dbHealth?.tables || []).map((tbl) => (
                    <span
                      key={tbl}
                      className="rounded bg-slate-100 dark:bg-slate-800 px-2 py-0.5 font-mono text-[11px]"
                    >
                      {tbl}
                    </span>
                  ))}
                </div>
              </div>
            </div>
          </SectionCard>
        </div>
      )}

      {/* Figma & AI Configuration Tab */}
      {tab === 'integrations' && (
        <div className="grid lg:grid-cols-2 gap-4">
          <SectionCard
            title="Figma Integration"
            subtitle={`Project-scoped Figma configuration for ${project?.name}`}
            actions={
              <Button size="sm" variant="secondary" asChild>
                <Link to="/figma-flow">Configure in Figma &amp; Flow</Link>
              </Button>
            }
          >
            <div className="space-y-2.5 text-xs">
              <div className="flex justify-between py-1.5 border-b border-border/70">
                <span className="text-muted">Token Status</span>
                <Badge className={figmaCfg?.token_configured ? 'bg-emerald-100 text-emerald-800' : 'bg-amber-100 text-amber-800'}>
                  {figmaCfg?.token_configured ? `Configured (${figmaCfg.token_masked || 'masked'})` : 'Not configured'}
                </Badge>
              </div>
              <div className="flex justify-between py-1.5 border-b border-border/70">
                <span className="text-muted">Token Source</span>
                <span className="font-mono">{figmaCfg?.token_source || '—'}</span>
              </div>
              <div className="flex justify-between py-1.5 border-b border-border/70">
                <span className="text-muted">Figma File Key</span>
                <span className="font-mono">{figmaCfg?.figma_file_key || 'Not set'}</span>
              </div>
              <div className="text-muted pt-1">
                Universal Figma access tokens are stored encrypted at the application level (reused across all projects) and are never exposed in logs or API payloads.
              </div>
            </div>
          </SectionCard>

          <SectionCard
            title="AI Runtime Policy"
            subtitle="Deterministic-first engineering; Cursor AI primary, Gemini optional fallback"
            actions={
              <Button size="sm" variant="secondary" onClick={() => setTab('ai')}>
                AI Configuration
              </Button>
            }
          >
            <div className="space-y-3 text-xs">
              <div className="rounded-xl border border-emerald-200 bg-emerald-50/60 dark:border-emerald-900/60 dark:bg-emerald-950/20 p-3.5 flex items-start gap-2.5">
                <Sparkles className="h-4 w-4 text-pass shrink-0 mt-0.5" />
                <div>
                  <div className="font-semibold text-navy-950 dark:text-white">Deterministic Core Active</div>
                  <p className="text-muted mt-0.5 leading-relaxed">
                    Figma parsing, navigation edge resolution, coverage calculations, locator matching, script AST validation, and HTML/Excel reporting execute 100% deterministically with zero LLM token consumption.
                  </p>
                </div>
              </div>
              <div className="rounded-xl border border-border p-3.5 space-y-1">
                <div className="font-semibold">Runtime AI Providers</div>
                <div className="text-muted">
                  Primary: <strong className="text-navy-950 dark:text-white">Cursor AI (Cursor SDK)</strong>; optional fallback:{' '}
                  <strong className="text-navy-950 dark:text-white">Google Gemini</strong>. AI only suggests (QA approval required) and never fabricates locators or test results.
                </div>
              </div>
            </div>
          </SectionCard>
        </div>
      )}

      {tab === 'ai' && <AiConfigurationPanel isAdmin={isAdmin} />}

      {/* Devices & Workers Tab */}
      {tab === 'workers' && (
        <div className="space-y-4">
          {msg && <AlertBanner tone="success" message={msg} />}
          {err && <AlertBanner tone="error" message={err} />}
          {isAdmin && (
            <SectionCard
              title="iOS Appium Host (Portal-wide)"
              subtitle="On a dedicated Mac portal host, leave the URL empty or use http://127.0.0.1:4723 for local Appium/XCUITest/WDA. From Windows, set a Tailscale/LAN Mac URL. Select any connected iPhone on Automation Execution — a fixed project UDID is not required."
              actions={
                <Button size="sm" variant="secondary" asChild>
                  <Link to="/execution">Open Execution</Link>
                </Button>
              }
            >
              <form onSubmit={onSaveIosExecutionConfig} className="grid md:grid-cols-2 gap-3">
                <div className="space-y-1 md:col-span-2">
                  <label className="text-xs font-semibold text-muted">Mac Appium URL (optional on local macOS)</label>
                  <Input
                    value={iosAppiumUrl}
                    onChange={(e) => setIosAppiumUrl(e.target.value)}
                    placeholder="http://127.0.0.1:4723 or http://100.x.x.x:4723/wd/hub"
                    disabled={iosConfigBusy}
                  />
                  <div className="text-[11px] text-muted">
                    Local Mac: <code>http://127.0.0.1:4723</code> (or leave empty to use the process default). Remote Mac from Windows: Tailscale/LAN IP — keep any path such as <code>/wd/hub</code>. Clearing the URL removes the portal-wide override.
                  </div>
                </div>
                <div className="space-y-1">
                  <label className="text-xs font-semibold text-muted">Preferred iPhone UDID (optional)</label>
                  <Input
                    value={iosPreferredUdid}
                    onChange={(e) => setIosPreferredUdid(e.target.value)}
                    placeholder="Optional hint only — select connected devices on Execution"
                    disabled={iosConfigBusy}
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-xs font-semibold text-muted">Mac SSH user (optional — remote Mac only)</label>
                  <Input
                    value={iosSshUser}
                    onChange={(e) => setIosSshUser(e.target.value)}
                    placeholder="e.g. pratima — key-based SSH, no password stored"
                    disabled={iosConfigBusy}
                  />
                  <div className="text-[11px] text-muted">
                    Remote Mac only: inventories UDIDs via SSH <code>idevice_id</code> / <code>xctrace</code>. On a local Mac portal host, USB inventory runs without SSH.
                  </div>
                </div>
                <div className="md:col-span-2 flex justify-end">
                  <Button type="submit" disabled={iosConfigBusy}>
                    {iosConfigBusy ? 'Saving…' : 'Save Portal-wide Remote iOS Settings'}
                  </Button>
                </div>
              </form>
            </SectionCard>
          )}
          <SectionCard
            title={`Registered Device Workers (${workers.length})`}
            subtitle="Inbound worker registry and physical device reservations"
          >
            {workers.length === 0 ? (
              <div className="text-xs text-muted py-4">
                No external device workers registered. Local Android devices connect through ADB; iOS sessions use the portal-wide Mac Appium host.
              </div>
            ) : (
              <div className="divide-y divide-border/70 text-sm">
                {workers.map((w) => (
                  <div key={w.id} className="py-3 space-y-1.5">
                    <div className="flex items-center justify-between gap-4">
                      <span className="font-semibold">{w.display_name}</span>
                      <Badge className="bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-200">
                        {w.status}
                      </Badge>
                    </div>
                    <div className="text-xs font-mono text-muted">{w.id}</div>
                    {w.devices.length > 0 && (
                      <ul className="text-xs text-muted pl-3 border-l-2 border-border space-y-0.5">
                        {w.devices.map((d) => (
                          <li key={d.udid}>
                            {d.device_name || d.udid} ({d.platform}) — {d.status}
                            {d.reserved_holder ? ` · held by ${d.reserved_holder}` : ''}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                ))}
              </div>
            )}
          </SectionCard>
        </div>
      )}

      {/* Users & Permissions Tab */}
      {tab === 'users' && (
        <div className="space-y-4">
          {msg && <AlertBanner tone="success" message={msg} />}
          {err && (
            <AlertBanner
              tone="error"
              message={err}
              action={
                userNotFoundEmail && isAdmin ? (
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => {
                      setNewUserEmail(userNotFoundEmail)
                      setShowCreateUser(true)
                    }}
                  >
                    Create &amp; Assign {userNotFoundEmail}
                  </Button>
                ) : undefined
              }
            />
          )}

          {isAdmin && showCreateUser && (
            <SectionCard
              title="Create Portal User"
              subtitle="Creates a local user account and optionally assigns them to the active project."
              actions={
                <Button size="sm" variant="ghost" onClick={() => setShowCreateUser(false)}>
                  Close
                </Button>
              }
            >
              <form onSubmit={onCreateUser} className="grid md:grid-cols-2 gap-3">
                <div className="space-y-1">
                  <label className="text-xs font-semibold text-muted">Email *</label>
                  <Input
                    type="email"
                    value={newUserEmail}
                    onChange={(e) => setNewUserEmail(e.target.value)}
                    placeholder="qa.member@company.local"
                    required
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-xs font-semibold text-muted">Display Name</label>
                  <Input
                    value={newUserName}
                    onChange={(e) => setNewUserName(e.target.value)}
                    placeholder="QA Engineer Name"
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-xs font-semibold text-muted">Initial Password (min 8 chars) *</label>
                  <Input
                    type="password"
                    minLength={8}
                    value={newUserPassword}
                    onChange={(e) => setNewUserPassword(e.target.value)}
                    required
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-xs font-semibold text-muted">Platform Role</label>
                  <select
                    className="h-9 w-full rounded-lg border border-border bg-surface px-3 text-sm"
                    value={newUserRole}
                    onChange={(e) => setNewUserRole(e.target.value)}
                  >
                    <option value="project_only">Project-scoped only (recommended)</option>
                    {roles.map((r) => (
                      <option key={r.slug} value={r.slug}>
                        {r.display_name}
                      </option>
                    ))}
                  </select>
                </div>
                <div className="md:col-span-2 flex justify-end gap-2">
                  <Button type="button" variant="secondary" onClick={() => setShowCreateUser(false)}>
                    Cancel
                  </Button>
                  <Button type="submit">Create &amp; Assign User</Button>
                </div>
              </form>
            </SectionCard>
          )}

          {project && (
            <SectionCard
              title={`Project Team — ${project.name}`}
              subtitle="Role-based access control scoped strictly to the active project"
              actions={
                isAdmin && (
                  <Button size="sm" variant="accent" onClick={() => setShowCreateUser((v) => !v)}>
                    Create User
                  </Button>
                )
              }
            >
              <div className="space-y-4">
                <ul className="text-sm divide-y divide-border/70">
                  {memberships.map((m) => (
                    <li key={m.id} className="py-2.5 flex flex-wrap items-center justify-between gap-3">
                      <div>
                        <span className="font-medium">{m.user_display_name}</span>{' '}
                        <span className="text-xs text-muted">({m.user_email})</span>
                      </div>
                      <div className="flex items-center gap-2">
                        {isAdmin ? (
                          <select
                            aria-label={`Role for ${m.user_email}`}
                            className="h-8 rounded-lg border border-border bg-surface px-2 text-xs"
                            value={m.role_slug}
                            onChange={(e) => onChangeMemberRole(m.user_id, e.target.value)}
                          >
                            {roles.map((r) => (
                              <option key={r.slug} value={r.slug}>
                                {r.display_name}
                              </option>
                            ))}
                          </select>
                        ) : (
                          <Badge className="bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-200">
                            {m.role_label}
                          </Badge>
                        )}
                      </div>
                    </li>
                  ))}
                  {memberships.length === 0 && (
                    <li className="py-3 text-xs text-muted">No project-specific memberships configured yet.</li>
                  )}
                </ul>

                {isAdmin && (
                  <form onSubmit={addMember} className="flex flex-wrap gap-2.5 items-end pt-3 border-t border-border/70">
                    <div className="space-y-1">
                      <label className="text-xs font-semibold text-muted">Assign Existing User by Email</label>
                      <Input
                        value={email}
                        onChange={(e) => setEmail(e.target.value)}
                        list="portal-user-emails"
                        placeholder="user@company.local"
                        className="w-60"
                        required
                      />
                      <datalist id="portal-user-emails">
                        {users.map((u) => (
                          <option key={u.id} value={u.email} />
                        ))}
                      </datalist>
                    </div>
                    <div className="space-y-1">
                      <label className="text-xs font-semibold text-muted">Project Role</label>
                      <select
                        className="h-9 rounded-lg border border-border bg-surface px-3 text-sm"
                        value={roleSlug}
                        onChange={(e) => setRoleSlug(e.target.value)}
                      >
                        {roles.map((r) => (
                          <option key={r.slug} value={r.slug}>
                            {r.display_name}
                          </option>
                        ))}
                      </select>
                    </div>
                    <Button type="submit">Add Member</Button>
                  </form>
                )}
              </div>
            </SectionCard>
          )}

          {isAdmin && (
            <SectionCard
              title={`Platform Users (${users.length})`}
              subtitle="Search accounts, deactivate/reactivate access, or perform secure password resets"
              actions={
                <div className="flex items-center gap-2">
                  <Input
                    className="h-8 w-52 text-xs"
                    placeholder="Search users…"
                    value={userSearch}
                    onChange={(e) => {
                      setUserSearch(e.target.value)
                      reloadUsers(e.target.value)
                    }}
                  />
                </div>
              }
            >
              <div className="divide-y divide-border/70 text-sm">
                {users.map((u) => (
                  <div key={u.id} className="py-2.5 flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <span className="font-medium">{u.display_name}</span>{' '}
                      <span className="text-xs font-mono text-muted">({u.email})</span>
                      {!u.is_active && (
                        <Badge className="ml-2 bg-red-100 text-red-700 text-[10px]">Deactivated</Badge>
                      )}
                    </div>
                    <div className="flex items-center gap-2">
                      <Badge className="bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-200">
                        {u.platform_role || 'Project-scoped'}
                      </Badge>
                      <Button size="sm" variant="ghost" onClick={() => onResetPassword(u)}>
                        Reset Password
                      </Button>
                      <Button size="sm" variant="secondary" onClick={() => onToggleUserActive(u)}>
                        {u.is_active ? 'Deactivate' : 'Reactivate'}
                      </Button>
                    </div>
                  </div>
                ))}
              </div>
            </SectionCard>
          )}
        </div>
      )}

      {/* Platform Readiness Tab */}
      {tab === 'readiness' && (
        <SectionCard
          title="Deployment Gates & Acceptance Checklist"
          subtitle="Evidence-based readiness from SQLite and requirement matrix"
          actions={
            <a href="/api/requirements/matrix/excel">
              <Button size="sm" variant="secondary">
                <Download className="h-3.5 w-3.5" />
                Requirement Matrix (Excel)
              </Button>
            </a>
          }
        >
          <div className="space-y-4">
            {acceptance && (
              <div className="rounded-xl border border-border bg-slate-50/70 dark:bg-slate-900/40 p-3.5 text-sm flex flex-wrap items-center justify-between gap-2">
                <div>
                  <span className="text-muted">Overall Acceptance: </span>
                  <strong className="capitalize">{acceptance.overall_status}</strong>
                </div>
                <span className="text-xs text-muted">
                  {acceptance.summary.fixture_dev_verified ?? 0} dev-verified checks
                </span>
              </div>
            )}
            {deployGates && (
              <div className="grid gap-2.5 sm:grid-cols-2">
                {deployGates.gates.map((g) => (
                  <div key={g.gate} className="rounded-xl border border-border p-3.5 flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold">
                      Gate {g.gate}: {g.title}
                    </span>
                    <Badge className="uppercase text-[10px] bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-200">
                      {g.status}
                    </Badge>
                  </div>
                ))}
              </div>
            )}
          </div>
        </SectionCard>
      )}
    </div>
  )
}
