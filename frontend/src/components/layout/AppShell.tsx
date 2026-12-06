import { Link, NavLink, Outlet } from 'react-router-dom'
import {
  LayoutDashboard,
  FileSpreadsheet,
  Crosshair,
  Code2,
  PlayCircle,
  BarChart3,
  FolderOpen,
  Moon,
  Sun,
  PanelLeftClose,
  PanelLeftOpen,
  Workflow,
  Settings,
} from 'lucide-react'
import { useEffect, useState } from 'react'
import { cn } from '@/lib/utils'
import { Button } from '@/components/ui/button'
import { useProject } from '@/lib/project'
import { useAuth } from '@/lib/auth'

const navItems = [
  { to: '/', label: 'Dashboard', icon: LayoutDashboard },
  { to: '/figma-flow', label: 'Figma & Flow', icon: Workflow },
  { to: '/test-cases', label: 'Test Cases', icon: FileSpreadsheet },
  { to: '/locators', label: 'Locators', icon: Crosshair },
  { to: '/scripts', label: 'Scripts', icon: Code2 },
  { to: '/execution', label: 'Execution', icon: PlayCircle },
  { to: '/reports', label: 'Reports', icon: BarChart3 },
]

const NEW_PROJECT = '__new__'

export function AppShell() {
  const [collapsed, setCollapsed] = useState(false)
  const [dark, setDark] = useState(() => localStorage.getItem('map-theme') === 'dark')
  const { project, projects, error, switchProject, createProject } = useProject()
  const { session } = useAuth()
  const [projectError, setProjectError] = useState<string | null>(null)

  useEffect(() => {
    document.documentElement.classList.toggle('dark', dark)
    localStorage.setItem('map-theme', dark ? 'dark' : 'light')
  }, [dark])

  const onProjectChange = async (value: string) => {
    setProjectError(null)
    try {
      if (value === NEW_PROJECT) {
        const name = window.prompt('New project name')?.trim()
        if (name) await createProject(name)
        return
      }
      await switchProject(Number(value))
    } catch (e: any) {
      setProjectError(String(e.message || e))
    }
  }

  return (
    <div className="min-h-screen flex">
      <aside
        className={cn(
          'sticky top-0 h-screen border-r border-border bg-navy-900 text-white transition-all duration-200 flex flex-col',
          collapsed ? 'w-[76px]' : 'w-[260px]',
        )}
      >
        <div className="flex items-center gap-3 px-4 h-16 border-b border-white/10">
          <div className="h-9 w-9 rounded-lg bg-accent/90 grid place-items-center font-display font-bold">M</div>
          {!collapsed && (
            <div>
              <div className="font-display font-bold tracking-tight leading-tight">Mobile Automation</div>
              <div className="text-xs text-slate-300">Portal</div>
            </div>
          )}
        </div>
        <div className="px-3 py-3 border-b border-white/10" title={project ? `Project: ${project.name}` : 'Project'}>
          {collapsed ? (
            <div className="h-9 w-9 mx-auto rounded-lg bg-white/10 grid place-items-center">
              <FolderOpen className="h-4 w-4" />
            </div>
          ) : (
            <div className="rounded-lg bg-white/10 px-3 py-2.5 space-y-1.5">
              <div className="flex items-center gap-2 text-[11px] uppercase tracking-wide text-slate-300">
                <FolderOpen className="h-3.5 w-3.5" /> Current project
              </div>
              <div className="font-display font-semibold leading-tight" data-testid="active-project-name">
                {project?.name ?? 'Loading…'}
              </div>
              {project && (
                <select
                  aria-label="Switch project"
                  className="w-full h-8 rounded-md border border-white/20 bg-navy-900 px-2 text-xs text-slate-100"
                  value={String(project.id)}
                  onChange={(e) => onProjectChange(e.target.value)}
                >
                  {projects.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name} ({p.counts.test_cases ?? 0} cases)
                    </option>
                  ))}
                  <option value={NEW_PROJECT}>+ New project…</option>
                </select>
              )}
              {projectError && <div className="text-[11px] text-red-300">{projectError}</div>}
            </div>
          )}
        </div>
        <nav className="flex-1 p-3 space-y-1">
          {navItems.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.to === '/'}
              className={({ isActive }) =>
                cn(
                  'flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-medium text-slate-200 hover:bg-white/10',
                  isActive && 'bg-white/15 text-white shadow-sm',
                )
              }
            >
              <item.icon className="h-4 w-4 shrink-0" />
              {!collapsed && <span>{item.label}</span>}
            </NavLink>
          ))}
        </nav>
        <div className="p-2 border-t border-white/10 flex items-center gap-1">
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8 text-white hover:bg-white/10"
            title={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
            onClick={() => setCollapsed((v) => !v)}
          >
            {collapsed ? <PanelLeftOpen className="h-4 w-4" /> : <PanelLeftClose className="h-4 w-4" />}
          </Button>
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8 text-white hover:bg-white/10"
            title={dark ? 'Light theme' : 'Dark theme'}
            onClick={() => setDark((v) => !v)}
          >
            {dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
          </Button>
          <Button
            variant="ghost"
            size="icon"
            className="h-8 w-8 text-white hover:bg-white/10"
            title="Knowledge Base"
            asChild
          >
            <Link to="/settings">
              <Settings className="h-4 w-4" />
            </Link>
          </Button>
        </div>
      </aside>
      <main className="flex-1 min-w-0">
        <header className="h-16 border-b border-border bg-surface/80 backdrop-blur sticky top-0 z-10 flex items-center justify-between px-6">
          <div>
            <div className="font-display text-lg font-bold text-navy-900 dark:text-white">Mobile Automation Portal</div>
            <div className="text-xs text-muted">Local-first Appium testing for Android & iOS</div>
          </div>
          <div className="flex items-center gap-3">
            {session && (
              <span className="text-xs text-muted hidden sm:block">
                {session.user.display_name}
                {session.role_label ? ` · ${session.role_label}` : ''}
              </span>
            )}
            {project && (
              <div className="flex shrink-0 items-center gap-2 whitespace-nowrap rounded-full border border-border bg-surface px-3 py-1.5 text-sm">
                <FolderOpen className="h-4 w-4 text-accent" />
                <span className="text-muted">Project:</span>
                <span className="font-semibold text-navy-900 dark:text-white">{project.name}</span>
              </div>
            )}
          </div>
        </header>
        <div className="p-6">
          {error && <div className="text-fail">Could not load project: {error}</div>}
          {project ? (
            <div key={project.id}>
              <Outlet />
            </div>
          ) : (
            !error && <div className="text-muted">Loading project…</div>
          )}
        </div>
      </main>
    </div>
  )
}
