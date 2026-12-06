import { useEffect, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { api, type ProjectMembership, type RoleOption, type UserSummary, type WorkerSummary } from '@/lib/api'
import { useAuth } from '@/lib/auth'
import { useProject } from '@/lib/project'

export function SettingsPage() {
  const { session, logout } = useAuth()
  const { project } = useProject()
  const [memberships, setMemberships] = useState<ProjectMembership[]>([])
  const [roles, setRoles] = useState<RoleOption[]>([])
  const [users, setUsers] = useState<UserSummary[]>([])
  const [email, setEmail] = useState('')
  const [roleSlug, setRoleSlug] = useState('qa_engineer')
  const [msg, setMsg] = useState<string | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [workers, setWorkers] = useState<WorkerSummary[]>([])
  const [deployGates, setDeployGates] = useState<Awaited<ReturnType<typeof api.deploymentGates>> | null>(null)
  const [acceptance, setAcceptance] = useState<Awaited<ReturnType<typeof api.acceptanceChecklist>> | null>(null)

  const isAdmin = session?.user.platform_role_slug === 'administrator'

  useEffect(() => {
    if (!project) return
    api.projectMemberships(project.id).then(setMemberships).catch(() => setMemberships([]))
    api.authRoles().then(setRoles).catch(() => setRoles([]))
    if (isAdmin) api.authUsers().then(setUsers).catch(() => setUsers([]))
    api.workers().then((r) => setWorkers(r.items)).catch(() => setWorkers([]))
    api.deploymentGates().then(setDeployGates).catch(() => setDeployGates(null))
    api.acceptanceChecklist().then(setAcceptance).catch(() => setAcceptance(null))
  }, [project, isAdmin])

  const addMember = async (e: FormEvent) => {
    e.preventDefault()
    if (!project) return
    setErr(null)
    setMsg(null)
    try {
      const row = await api.addProjectMembership(project.id, { user_email: email.trim(), role_slug: roleSlug })
      setMemberships((prev) => [...prev.filter((m) => m.user_id !== row.user_id), row])
      setEmail('')
      setMsg('Membership added')
    } catch (ex: unknown) {
      setErr(String((ex as Error).message || ex))
    }
  }

  return (
    <div className="max-w-3xl space-y-8">
      <div>
        <h1 className="font-display text-2xl font-bold">Settings</h1>
        <p className="text-sm text-muted">Account and project team (not primary navigation).</p>
      </div>

      <section className="rounded-xl border border-border p-5 space-y-3">
        <h2 className="font-semibold">Account</h2>
        {session && (
          <div className="text-sm space-y-1">
            <div>
              <span className="text-muted">Signed in as </span>
              <span className="font-medium">{session.user.display_name}</span> ({session.user.email})
            </div>
            <div>
              <span className="text-muted">Role on active project: </span>
              <span className="font-medium">{session.role_label || '—'}</span>
            </div>
          </div>
        )}
        <div className="flex gap-2">
          <Button variant="secondary" onClick={() => logout().catch(() => undefined)}>
            Sign out
          </Button>
          <Button variant="ghost" asChild>
            <Link to="/settings/knowledge">Knowledge base</Link>
          </Button>
        </div>
      </section>

      {project && (
        <section className="rounded-xl border border-border p-5 space-y-4">
          <h2 className="font-semibold">Project team — {project.name}</h2>
          <ul className="text-sm divide-y divide-border">
            {memberships.map((m) => (
              <li key={m.id} className="py-2 flex justify-between gap-4">
                <span>
                  {m.user_display_name} <span className="text-muted">({m.user_email})</span>
                </span>
                <span className="text-muted">{m.role_label}</span>
              </li>
            ))}
            {memberships.length === 0 && <li className="py-2 text-muted">No memberships yet.</li>}
          </ul>
          {isAdmin && (
            <form onSubmit={addMember} className="flex flex-wrap gap-2 items-end">
              <label className="text-sm space-y-1">
                <span>User email</span>
                <Input value={email} onChange={(e) => setEmail(e.target.value)} className="w-56" required />
              </label>
              <label className="text-sm space-y-1">
                <span>Role</span>
                <select
                  className="h-9 rounded-md border border-border bg-surface px-2 text-sm"
                  value={roleSlug}
                  onChange={(e) => setRoleSlug(e.target.value)}
                >
                  {roles.map((r) => (
                    <option key={r.slug} value={r.slug}>
                      {r.display_name}
                    </option>
                  ))}
                </select>
              </label>
              <Button type="submit">Add member</Button>
            </form>
          )}
          {msg && <p className="text-sm text-green-700">{msg}</p>}
          {err && <div className="text-sm text-fail">{err}</div>}
        </section>
      )}

      {(deployGates || acceptance) && (
        <section className="rounded-xl border border-border p-5 space-y-4">
          <h2 className="font-semibold">Platform readiness</h2>
          <p className="text-sm text-muted">Deployment gates (§31) and acceptance checklist (§30) — evidence from SQLite and docs only.</p>
          {acceptance && (
            <div className="text-sm">
              <span className="text-muted">Acceptance: </span>
              <span className="font-medium">{acceptance.overall_status}</span>
              <span className="text-muted"> · {acceptance.summary.fixture_dev_verified ?? 0} dev-verified checks</span>
            </div>
          )}
          {deployGates && (
            <ul className="text-sm grid gap-2 sm:grid-cols-2">
              {deployGates.gates.map((g) => (
                <li key={g.gate} className="rounded-lg border border-border px-3 py-2">
                  <div className="flex justify-between gap-2">
                    <span className="font-medium">
                      Gate {g.gate}: {g.title}
                    </span>
                    <span className="text-muted uppercase text-xs">{g.status}</span>
                  </div>
                </li>
              ))}
            </ul>
          )}
          <div className="flex flex-wrap gap-2">
            <Button variant="ghost" size="sm" asChild>
              <a href="/api/requirements/matrix/excel">Requirement matrix (Excel)</a>
            </Button>
            {project && (
              <Button variant="ghost" size="sm" asChild>
                <Link to="/">Open dashboard readiness</Link>
              </Button>
            )}
          </div>
        </section>
      )}

      <section className="rounded-xl border border-border p-5 space-y-3">
        <h2 className="font-semibold">Device workers</h2>
        <p className="text-sm text-muted">Read-only registry status (§16). Workers connect inbound; no ADB/Appium endpoints here.</p>
        <ul className="text-sm divide-y divide-border">
          {workers.map((w) => (
            <li key={w.id} className="py-2 space-y-1">
              <div className="flex justify-between gap-4">
                <span className="font-medium">{w.display_name}</span>
                <span className="text-muted">{w.status}</span>
              </div>
              <div className="text-muted text-xs font-mono">{w.id}</div>
              {w.devices.length > 0 && (
                <ul className="text-xs text-muted pl-2 border-l border-border ml-1">
                  {w.devices.map((d) => (
                    <li key={d.udid}>
                      {d.device_name || d.udid} ({d.platform}) — {d.status}
                      {d.reserved_holder ? ` · held by ${d.reserved_holder}` : ''}
                    </li>
                  ))}
                </ul>
              )}
            </li>
          ))}
          {workers.length === 0 && <li className="py-2 text-muted">No workers registered yet.</li>}
        </ul>
      </section>

      {isAdmin && users.length > 0 && (
        <section className="rounded-xl border border-border p-5 space-y-2">
          <h2 className="font-semibold">Platform users</h2>
          <ul className="text-sm space-y-1">
            {users.map((u) => (
              <li key={u.id}>
                {u.email} — {u.platform_role || 'project-only'}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  )
}